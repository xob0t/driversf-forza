"""Factory paint palettes for converted Forza cars (the SPSR shader param sets).

A DSF vehicle's full entry holds NONR/SPSR (research/lights.md, "Paint"):

    SPID  u32 vehicle (spool) ID
    SPSS  paint palette: 1 to 14 SPSP in vanilla, one per paint choice; the game picks
          one per spawned car (garageSpawnVehicle passes the index as `shader`)
          SPSP  9 MARP render parameters (7 on two vehicles):
                g_vec4TintColour1_Alpha  (x, 1, z, 1) metallic, (0, 0, 0, 1) solid;
                                         ignored by vanilla, used by port stripes (tint1)
                g_vec3TintColour2        the albedo, linear RGB (shown where the
                                         fresnel term is 0)
                g_vec3TintColour3        mixed in by the fresnel term
                                         bias + (1 - bias) (1 - N.E)^power
                g_fresnelpower, g_fresnelbias, g_hCustomFresnelPower,
                g_hCustomReflectionAmount, g_hSecondSpecularIntensity,
                g_hSecondSpecularPower
    SPSS  1 SPSP: g_shadowDepthOffset
    SPSS  1 SPSP: g_vec4WheelBlurColour

These override the shared paint material GLOBAL_Chassis. A ported car keeps
its host's palette (the Desanne's ten colours). This module builds one from the
car's factory colours in the Forza game database (gamedb.slt Combo_Colors:
Ordinal = Data_Car.Id, Sequence, Metallic, RGB), by the mapping of
research/paint-re.md ("From a Forza colour to the palette"):

- colours 2 and 3: solve for the swatch on a median sunlit panel. Keep chroma above
  the black point of the grade, bound unoccluded diffuse light,
  including its spatial bloom, and use the live Fresnel mix for clearcoat
  transmission (paint-re.md sections 8 and 9);
- the clear coat: the reflection from Forza's FresnelScalar, the second specular from its
  metallic lobes (Shared.zip's Normal.xml and Metallic.xml layers).

    uv run dsff paint colours out/cache/fh1/gamedb.slt NIS_370Z_10
    uv run dsff paint palette <archive> --id 304
    uv run dsff paint survey [--list tools/batches/all.txt] [--build out/build]
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import functools
import json
import math
import os
import re
import sqlite3
import struct
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.formats.chnk import Entry, child, entry_size, leaf_bytes
from dsfforza.game import game_paths

# Driver.exe 1.04, 0x88c1e0: the SPSS reader stops at 16 SPSPs (paint-re.md section 7).
MAX_COLOURS = 16


@dataclass
class ForzaColour:
    sequence: int
    rgb: tuple[int, int, int]  # sRGB bytes: the swatch
    metallic: bool
    colour_class: str
    body: dict = field(default_factory=dict)  # the colour's own `body` settings (colour_settings)
    stripe: tuple[int, int, int] | None = None  # active override on the bound atlas
    ordinal: int | None = None
    base_texture: str | None = None  # Combo_Colors.BaseTexture, case folded
    has_race_livery: bool = False
    source_stripe: tuple[int, int, int] | None = None  # StripeColors.ColorStripe, sRGB bytes
    atlas_matches: bool = True
    base_index: int = 0  # zero-based unique BaseTexture index in first-Sequence order (#1209)


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def parse_body(text: str) -> dict:
    """A ShaderSettings XML's `body` technique as {parameter: value}: scalars as floats,
    colours (r, g, b[, a]) as linear RGB, converted from sRGB as Forza converts them before
    the upload (unclamped; forza-lenses-re.md section 7, #379)."""
    m = re.search(r"<body\s*>(.*?)</body\s*>", re.sub(r"<!--.*?-->", "", text, flags=re.S), re.S | re.I)
    out: dict = {}
    for name, attrs in re.findall(r"<(\w+)\s+([^<>]*?)/>", m.group(1) if m else ""):
        kv = dict(re.findall(r"""(\w+)\s*=\s*["']([^"']*)["']""", attrs))
        try:
            if "value" in kv:
                out[name] = float(kv["value"])
            elif all(c in kv for c in "rgb"):
                out[name] = tuple(srgb_to_linear(float(kv[c])) for c in "rgb")
        except ValueError:
            continue
    return out


def colour_settings(folder: Path | None, sequence: int) -> dict:
    """The colour's `body` settings from the car's ColorShaderSettings<sequence>.xml
    (port_car.extract_colour_settings puts it beside the car's files); {} without one."""
    want = f"colorshadersettings{sequence}.xml"
    folder = Path(folder) if folder is not None else None
    path = next((q for q in folder.iterdir() if q.name.lower() == want), None) if folder and folder.is_dir() else None
    return parse_body(path.read_text(encoding="utf-8", errors="replace")) if path else {}


def _finish_key(colour: ForzaColour) -> tuple:
    """Equivalence key for the DSF GPCH 26 paint parameters shade(colour) emits.
    When Tint2 == Tint3 the fresnel mix drops out identically; when refl == 0
    custom Fresnel power drops out identically; when s2i == 0 the broad specular
    power drops out identically (paint-re.md section 1)."""
    params = shade(colour)
    c2, c3 = params["g_vec3TintColour2"], params["g_vec3TintColour3"]
    refl = params["g_hCustomReflectionAmount"]
    s2i = params["g_hSecondSpecularIntensity"]
    return (
        c2,
        c3,
        (params["g_fresnelpower"], params["g_fresnelbias"]) if c2 != c3 else (),
        params["g_hCustomFresnelPower"] if refl > 0 else 0.0,
        refl,
        s2i,
        params["g_hSecondSpecularPower"] if s2i > 0 else 0.0,
    )


def _add_distinct_finish(colour: ForzaColour, group: list[tuple[ForzaColour, tuple | None]]) -> bool:
    """Append `colour` to `group` (same (RGB, metallic)) and return True if its resolved
    DSF finish differs from every earlier entry in `group`; otherwise return False.
    Checks layered Forza body settings first to skip shading identical livery repeats."""
    body = body_settings(colour)
    if any(body_settings(prev) == body for prev, _ in group):
        return False
    finish = _finish_key(colour)
    for i, (prev, prev_key) in enumerate(group):
        if prev_key is None:
            prev_key = _finish_key(prev)
            group[i] = (prev, prev_key)
        if prev_key == finish:
            return False
    group.append((colour, finish))
    return True


def _bound_atlas(folder: Path) -> str | None:
    """The sheet actually extracted, including legacy caches. Fail closed on broken stamps."""
    from dsfforza.convert import forza_materials as fm

    selected = fm.selected_base(folder, "nodamage.xds")
    if selected is not None:
        return selected.stem.lower() + ".tga"
    if not (source := folder / "source.json").is_file():
        return "nodamage.tga"
    try:
        stamp = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(stamp, dict) or not isinstance(variants := stamp.get("variants", {}), dict):
        return None
    filename = variants.get("nodamage.xds", "nodamage.xds")
    return Path(filename).stem.lower() + ".tga" if isinstance(filename, str) else None


def _available_atlases(folder: Path) -> set[str]:
    """All factory main-sheet `.tga` names readable from `folder` (#1209).

    Uses `forza_materials.available_base_sheets` when `.xds` files are present;
    falls back to `_bound_atlas` for metadata-only folders without `.xds` files.
    """
    from dsfforza.convert import forza_materials as fm

    sheets = fm.available_base_sheets(folder)
    if sheets is None:
        return set()
    mains = {Path(name).stem + ".tga" for name in sheets if name.endswith(".xds") and not name.endswith("_lod0.xds")}
    if mains:
        return mains
    bound = _bound_atlas(folder)
    return {bound} if bound else set()


def _factory_rows(db: sqlite3.Connection, media: str) -> list[sqlite3.Row]:
    """Allow older/reduced databases without artwork fields or the optional stripe table."""
    car_fields = {r[1].lower() for r in db.execute("PRAGMA table_info(Data_Car)")}
    combo_fields = {r[1].lower() for r in db.execute("PRAGMA table_info(Combo_Colors)")}
    race = "d.HasRaceLivery" if "hasracelivery" in car_fields else "NULL"
    base = "lower(trim(c.BaseTexture))" if "basetexture" in combo_fields else "NULL"
    stripe_fields = {r[1].lower() for r in db.execute("PRAGMA table_info(StripeColors)")}
    stripes = {"ordinal", "sequence", "colorstripe"} <= stripe_fields
    stripe = "s.ColorStripe" if stripes else "NULL"
    join = "LEFT JOIN StripeColors s ON s.Ordinal=c.Ordinal AND s.Sequence=c.Sequence " if stripes else ""
    db.row_factory = sqlite3.Row
    return db.execute(
        f"SELECT d.Id, c.Sequence, c.RGB, c.Metallic, coalesce(k.ColorClass, ''), {race}, {base} AS base, {stripe} "
        "FROM Data_Car d JOIN Combo_Colors c ON c.Ordinal = d.Id "
        "LEFT JOIN List_ColorClass k ON k.ColorClassId = c.ColorClassId "
        f"{join}WHERE d.MediaName = ? COLLATE NOCASE ORDER BY c.Sequence",
        (media,),
    ).fetchall()


def _rgb_bytes(rgb: int) -> tuple[int, int, int]:
    return ((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255)


def forza_colours(gamedb: Path, media: str, folder: Path | None = None) -> list[ForzaColour]:
    """Distinct factory finishes in Sequence order, including artwork DSF cannot yet switch.

    ColorShaderSettings<N>.xml belongs to sequence N in this ordinal's car zip.
    Only the bound sheet can use a stripe override. The race program (b134)
    always samples texture RGB, even when StripeColors has a row (paint-re.md).
    """
    try:
        with contextlib.closing(sqlite3.connect(Path(gamedb).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = _factory_rows(db, media)
    except sqlite3.Error:
        return []
    if not rows:
        return []
    # A DB-only query predicts a single-sheet default extraction. A folder with
    # Phase-1 `base_textures/` (or loose named sheets) exposes all available bases (#1209).
    available = _available_atlases(folder) if folder is not None else ({rows[0]["base"]} if rows[0]["base"] else set())
    out = []
    seen: dict[tuple, list[tuple[ForzaColour, tuple | None]]] = {}
    for ordinal, seq, rgb, metallic, cls, race, base, value in rows:
        matches = bool(base and base in available)
        stripe = _rgb_bytes(value) if value is not None else None
        colour = ForzaColour(
            seq,
            _rgb_bytes(rgb),
            bool(metallic),
            cls,
            colour_settings(folder, seq),
            stripe=stripe if matches and race == 0 else None,
            ordinal=ordinal,
            base_texture=base,
            has_race_livery=race == 1,
            source_stripe=stripe,
            atlas_matches=matches,
        )
        key = (colour.rgb, colour.metallic, base, stripe if race != 1 else None)
        if key not in seen:
            seen[key] = [(colour, None)]
        elif not _add_distinct_finish(colour, seen[key]):
            continue
        out.append(colour)
    return out


def active_base_textures(colours: list[ForzaColour]) -> list[str]:
    """Ordered unique available `BaseTexture` names in `colours` when multi-base is active (2..7)."""
    from dsfforza.convert import decal_shaders as fx

    ordered = list(dict.fromkeys(c.base_texture for c in colours if c.atlas_matches and c.base_texture))
    ordered = ordered[: len(fx.BASE_TEXTURES)]
    return ordered if len(ordered) >= 2 else []


def _single_atlas_palette(colours: list[ForzaColour]) -> list[ForzaColour]:
    """Project unavailable finishes onto available sheets before applying the 16-slot limit (#1209).

    An unavailable sheet cannot add a paint choice by itself. Keep its body
    finish only if no equivalent is available on an extracted sheet.
    """
    available: dict[tuple, list[tuple[ForzaColour, tuple | None]]] = {}
    out = []
    for colour in sorted(colours, key=lambda c: not c.atlas_matches):
        group = available.setdefault((colour.rgb, colour.metallic), [])
        if colour.atlas_matches or not group:
            group.append((colour, None))
        elif not _add_distinct_finish(colour, group):
            continue
        out.append(colour)
    return sorted(out, key=lambda c: c.sequence)


def pick_colours(colours: list[ForzaColour], limit: int = MAX_COLOURS) -> list[ForzaColour]:
    """Take distinct playable finishes in factory order (paint-re.md section 7) and assign
    zero-based `base_index` in first-Sequence order when 2+ base sheets are active (#1209)."""
    if any(not c.atlas_matches for c in colours):
        colours = _single_atlas_palette(colours)
    picked = colours[: max(0, min(limit, MAX_COLOURS))]
    bases = active_base_textures(picked)
    if not bases:
        return picked
    index_of = {name: i for i, name in enumerate(bases)}
    return [
        replace(c, base_index=index_of[c.base_texture] if c.atlas_matches and c.base_texture in index_of else 0)
        for c in picked
    ]


# --- MARP / SPSP ------------------------------------------------------------------


def parse_marp(data: bytes) -> tuple[str, bytes, int]:
    return data[:32].split(b"\0", 1)[0].decode("latin-1"), data[32:48], struct.unpack_from("<I", data, 48)[0]


def marp_value(data: bytes):
    _name, value, kind = parse_marp(data)
    if kind == 1:
        return struct.unpack_from("<f", value)[0]
    if kind == 3:
        return struct.unpack_from("<4f", value)
    return value


def set_marp(data: bytes, value) -> bytes:
    _name, raw, kind = parse_marp(data)
    if kind == 1:
        raw = struct.pack("<f", value) + raw[4:]
    elif kind == 3:
        raw = struct.pack("<4f", *value)
    return data[:32] + raw + data[48:]


_current = leaf_bytes


def spsp_params(stream, spsp: Entry) -> dict:
    out = {}
    for p in spsp.children or []:
        if p.tag == "MARP":
            data = _current(stream, p)
            out[parse_marp(data)[0]] = marp_value(data)
    return out


def palette_set(stream, full: Entry) -> Entry | None:
    """The SPSS whose SPSPs carry the paint colours (the first in vanilla)."""
    spsr = next((c for c in child(full, "NONR").children if c.tag == "SPSR"), None)
    if spsr is None:
        return None
    for spss in spsr.children:
        if spss.tag == "SPSS" and spss.children and "g_vec3TintColour2" in spsp_params(stream, spss.children[0]):
            return spss
    return None


def set_wheel_blur_colour(stream, full: Entry, rgb) -> bool:
    """Set g_vec4WheelBlurColour (SPSR's third set) to (r, g, b, 1): what the wheel's blur
    disc multiplies its grey by (forza2dsf.wheel_blur_section; vanilla: a grey per vehicle,
    1.0 on 37 of 150). False if the entry has no such parameter."""
    spsr = next((c for c in child(full, "NONR").children if c.tag == "SPSR"), None)
    done = False
    for spss in spsr.children if spsr is not None else []:
        for spsp in spss.children or []:
            for p in spsp.children or []:
                if p.tag == "MARP":
                    data = _current(stream, p)
                    if parse_marp(data)[0] == "g_vec4WheelBlurColour":
                        p.payload = set_marp(data, (*(float(c) for c in rgb[:3]), 1.0))
                        done = True
    return done


def tint1(*, metallic: bool, stripe: tuple[float, float, float] | None) -> tuple[float, float, float, float]:
    """Port palette convention. Vanilla ignores this float4 (forza-decal-re.md section 1).
    Keep Y for metallic and mark a live stripe with W = -1 - blue so black is distinct
    from no override, including on old archives with nonzero X/Z.
    """
    if stripe is None:
        return (0.0, float(metallic), 0.0, 1.0)
    r, g, b = stripe
    return (r, float(metallic), g, -1.0 - b)


def stripe_colour(params: dict) -> tuple[float, float, float] | None:
    value = params.get("g_vec4TintColour1_Alpha")
    if value is None or value[3] > -1:
        return None
    return value[0], value[2], -1.0 - value[3]


def is_metallic(params: dict) -> bool:
    return params["g_vec4TintColour1_Alpha"][1] > 0.5


# --- what an entry shows ----------------------------------------------------------------


def _fresnel(params: dict, ndv):
    power, bias = params["g_fresnelpower"], params["g_fresnelbias"]
    return bias + (1 - bias) * (1 - ndv) ** power


_AREA_STEPS = 32
_AREA_NDV = tuple((k + 0.5) / _AREA_STEPS for k in range(_AREA_STEPS))


def apparent(params: dict) -> tuple[float, float, float]:
    """The albedo an entry shows (linear RGB): colour 2 mixed toward colour 3 by the fresnel
    term taken literally (research/paint-re.md, "Fresnel"), averaged over the projected area
    (N.E weighted). A low-power entry shows mostly colour 3, a flat or high-power one colour 2."""
    w = sum(x * _fresnel(params, x) for x in _AREA_NDV) / sum(_AREA_NDV)
    c2, c3 = params["g_vec3TintColour2"][:3], params["g_vec3TintColour3"][:3]
    return tuple(a + w * (b - a) for a, b in zip(c2, c3))


# --- the screen by day (research/paint-re.md, "Colour space and the screen") -------------

# ClearDay's post chain (research/lights-re.md): exposure from the adapted luminance with
# g_vLuminanceControl (HDRTonemapOffset 2, .w 0.3) and g_fMiddleGrey, Reinhard on Rec. 709
# luminance with white W, the colour grade, sRGB.
REC709 = np.array([0.2125, 0.7154, 0.0721])
# Bright pass 0CFF7616 uses unexposed Rec. 601 and ClearDay's g_vThreshold.x
# (research/lights-re.md, "Bloom threshold").
REC601 = np.array([0.299, 0.587, 0.114])
BLOOM_THRESHOLD = 0.5
# ClearDay 5F91AEC4 accumulates six unit-weight blurs in both RGB and alpha.
# 2F0359F4 multiplies them before applying c0.rgb (paint-re.md section 9).
BLOOM_GAIN = 0.1 * 6**2
TONEMAP_OFFSET, LUMINANCE_W, MIDDLE_GREY, WHITE = 2.0, 0.3, 1.5, 5.0
# The light on sunlit paint over its albedo in the frames dumped in game (33 sunlit dumps):
# median 2.13, facing the sun 3.0, turned from it 0.8; their adapted luminance about 0.2.
# A palette colour "shows" screen(LIGHT_REF x A), the median sunlit panel.
LIGHT_REF, LIGHT_SUN, LIGHT_AWAY = 2.13, 3.0, 0.8
LA_REF = 0.2

# The colour grade: ClearDay's 16^3 A8R8G8B8 volume in the game's media/SfxMisc.fchunk, the
# DDS after the chunk with GRADE_UID. Without the game's SfxMisc.fchunk (CI / offline), the
# fallback uses the monotone neutral diagonal [i, i, i] of src/dsfforza/data/paint_grade.json
# applied separably per channel: the 98-frame 3D fit sampled neutrals densely, whereas its
# unsampled off-diagonal octants extrapolated to grey under Laplacian smoothing (#811).
GRADE_UID = bytes.fromhex("0012e109a4d88c2d")
GRADE_FIT = REPO / "src" / "dsfforza" / "data" / "paint_grade.json"

_GRADE_STATE: dict[str, object] = {"override": None, "active_key": None}


def _child_ci(folder: Path, name: str, *, want_dir: bool) -> Path | None:
    """Case-insensitive child lookup so media/SfxMisc.fchunk resolves on Linux and WASM too."""
    direct = folder / name
    if direct.is_dir() if want_dir else direct.is_file():
        return direct
    if not folder.is_dir():
        return None
    want = name.lower()
    for entry in folder.iterdir():
        if entry.name.lower() == want and (entry.is_dir() if want_dir else entry.is_file()):
            return entry
    return None


def find_grade_file(path: Path | str | None) -> Path | None:
    """Locate media/SfxMisc.fchunk from a game folder, backup folder, archive inside it,
    or direct path to SfxMisc.fchunk; None if absent."""
    if not path:
        return None
    p = Path(path)
    if p.is_file():
        if p.name.lower() == "sfxmisc.fchunk":
            return p
        game = game_paths.game_dir_of(p)
        if game is not None:
            p = game
        else:
            for parent in p.resolve().parents[:3]:
                media = _child_ci(parent, "media", want_dir=True)
                if media is not None:
                    found = _child_ci(media, "SfxMisc.fchunk", want_dir=False)
                    if found is not None:
                        return found
            return None
    if not p.is_dir():
        return None
    candidates = [p.parent, p] if p.name in game_paths.BACKUPS else [p]
    for root in candidates:
        media = _child_ci(root, "media", want_dir=True)
        if media is not None:
            found = _child_ci(media, "SfxMisc.fchunk", want_dir=False)
            if found is not None:
                return found
    return None


def read_game_grade(path: Path) -> np.ndarray | None:
    """Read ClearDay's 16^3 display-linear grade LUT from a DSF SfxMisc.fchunk file."""
    data = path.read_bytes()
    at = data.find(GRADE_UID)
    dds = data.find(b"DDS ", at) if at >= 0 else -1
    if 0 <= dds - at <= 64 and dds + 128 + 16 * 16 * 16 * 4 <= len(data):
        vol = np.frombuffer(data, np.uint8, 16 * 16 * 16 * 4, dds + 128).reshape(16, 16, 16, 4)  # [b, g, r, BGRA]
        return np.transpose(vol[..., [2, 1, 0]], (2, 1, 0, 3)).astype(np.float64) / 255
    return None


@functools.cache
def fallback_grade_lut() -> np.ndarray:
    """Offline fallback 16^3 grade LUT from paint_grade.json's monotone neutral diagonal.

    The 98-frame 3D fit in paint_grade.json collapsed unsampled green/cyan/magenta octants
    toward grey (max(G-R) = 0.238, 839 non-monotonic axis steps), driving pastel green
    swatches such as MG_MGA_58 seq 2 (163, 237, 189) to the 1e-4 solver floor (#811).
    Restricting the fallback to the densely sampled neutral diagonal [i, i, i], monotonised
    per channel and applied separably, removes all off-diagonal extrapolation while keeping
    copyrighted DSF assets out of the repository.
    """
    raw = np.array(json.loads(GRADE_FIT.read_text())["lut"], np.float64)
    n = raw.shape[0]
    idx = np.arange(n)
    diag = np.maximum.accumulate(raw[idx, idx, idx], axis=0)
    lut = np.empty((n, n, n, 3), np.float64)
    lut[..., 0] = diag[:, 0][:, None, None]
    lut[..., 1] = diag[:, 1][None, :, None]
    lut[..., 2] = diag[:, 2][None, None, :]
    return lut


@functools.cache
def _load_grade_for_key(key: tuple[str, str]) -> tuple[str, np.ndarray]:
    override, env_dir = key
    for candidate in (override, env_dir):
        found = find_grade_file(candidate)
        if found is not None:
            lut = read_game_grade(found)
            if lut is not None:
                return "game", lut
    return "fallback", fallback_grade_lut()


def _current_grade_key() -> tuple[str, str]:
    override = _GRADE_STATE["override"]
    return (str(override) if override else "", os.environ.get("DSF_GAME_DIR") or "")


def _sync_grade_cache() -> tuple[str, str]:
    key = _current_grade_key()
    if key != _GRADE_STATE["active_key"]:
        _swatch_albedo_cached.cache_clear()
        _bounded_swatch_cached.cache_clear()
        _highlight_bounds_cached.cache_clear()
        _GRADE_STATE["active_key"] = key
    return key


def _clear_grade_caches() -> None:
    _load_grade_for_key.cache_clear()
    fallback_grade_lut.cache_clear()
    _swatch_albedo_cached.cache_clear()
    _bounded_swatch_cached.cache_clear()
    _highlight_bounds_cached.cache_clear()
    _GRADE_STATE["active_key"] = None


@contextlib.contextmanager
def use_grade(path: Path | str | None):
    """Temporarily point grade_lut() at a DSF game folder or SfxMisc.fchunk path."""
    saved = _GRADE_STATE["override"]
    _GRADE_STATE["override"] = str(path) if path else None
    _sync_grade_cache()
    try:
        yield
    finally:
        _GRADE_STATE["override"] = saved
        _sync_grade_cache()


def grade_source() -> str:
    """'game' when ClearDay's LUT is loaded from SfxMisc.fchunk, else 'fallback'."""
    return _load_grade_for_key(_sync_grade_cache())[0]


def grade_lut() -> np.ndarray:
    """The grade as [r, g, b, 3] display-linear floats: ClearDay from SfxMisc.fchunk, else fallback."""
    return _load_grade_for_key(_sync_grade_cache())[1]


_DEFAULT_GRADE_LUT = grade_lut
grade_lut.cache_clear = _clear_grade_caches  # type: ignore[attr-defined]


def grade3d(c, lut: np.ndarray | None = None) -> np.ndarray:
    """Trilinear lookup of colours (..., 3) in 0..1 in a 16^3 grade (default grade_lut())."""
    lut = grade_lut() if lut is None else lut
    n = lut.shape[0] - 1
    arr = np.asarray(c, np.float64)
    if arr.ndim == 1 and arr.shape[0] == 3:
        x0 = min(max(float(arr[0]), 0.0), 1.0) * n
        x1 = min(max(float(arr[1]), 0.0), 1.0) * n
        x2 = min(max(float(arr[2]), 0.0), 1.0) * n
        i0 = min(int(x0), n - 1)
        i1 = min(int(x1), n - 1)
        i2 = min(int(x2), n - 1)
        f0, f1, f2 = x0 - i0, x1 - i1, x2 - i2
        g0, g1, g2 = 1.0 - f0, 1.0 - f1, 1.0 - f2
        cube = lut[i0 : i0 + 2, i1 : i1 + 2, i2 : i2 + 2]
        return (
            (g0 * g1 * g2) * cube[0, 0, 0]
            + (g0 * g1 * f2) * cube[0, 0, 1]
            + (g0 * f1 * g2) * cube[0, 1, 0]
            + (g0 * f1 * f2) * cube[0, 1, 1]
            + (f0 * g1 * g2) * cube[1, 0, 0]
            + (f0 * g1 * f2) * cube[1, 0, 1]
            + (f0 * f1 * g2) * cube[1, 1, 0]
            + (f0 * f1 * f2) * cube[1, 1, 1]
        )
    x = np.clip(arr, 0, 1) * n
    i0 = np.minimum(np.floor(x).astype(int), n - 1)
    f = x - i0
    out = 0
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (
                    (f[..., 0] if dr else 1 - f[..., 0])
                    * (f[..., 1] if dg else 1 - f[..., 1])
                    * (f[..., 2] if db else 1 - f[..., 2])
                )
                out = out + w[..., None] * lut[i0[..., 0] + dr, i0[..., 1] + dg, i0[..., 2] + db]
    return out


def exposure(la: float) -> float:
    return TONEMAP_OFFSET + (MIDDLE_GREY - TONEMAP_OFFSET) * min(1.0, max(0.0, 1.5 - LUMINANCE_W / (2 * la)))


def tonemap(hdr, e: float) -> np.ndarray:
    hdr = np.asarray(hdr, np.float64)
    lum = hdr @ REC709
    return hdr * (e * (1 + e * lum / WHITE**2) / (1 + e * lum))[..., None]


def encode_srgb(x) -> np.ndarray:
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def screen(hdr, la: float = LA_REF) -> np.ndarray:
    """sRGB (0..1) on screen of HDR colours (..., 3) at adapted luminance la."""
    return encode_srgb(grade3d(tonemap(hdr, exposure(la))))


_DEFAULT_SCREEN = screen


def knee(a, la: float = LA_REF, *, bloom: bool = False) -> float:
    """Largest albedo peak before the sun-facing panel clips in the bright pass or grade."""
    a = np.asarray(a, np.float64)
    peak = float(a.max())
    if peak == 0:
        return 1.0
    # ClearDay samples the last LUT texel centre at tone-mapped 1 (paint-re.md section 7).
    # For hue h with max(h) = 1, Y = luminance(h), x = exposure * LIGHT_SUN * peak,
    # the first channel gets there at x (1 + x Y / W^2) / (1 + x Y) = 1.
    # Rationalise the positive quadratic root to avoid cancellation near the primaries.
    hue = a / peak
    y = float(hue @ REC709)
    x = 2 / (1 - y + ((1 - y) ** 2 + 4 * y / WHITE**2) ** 0.5)
    # The other branch clips sat(Y601 - (La + threshold)) before the bloom blur.
    # On light neutrals this reaches 1 before any grade coordinate does.
    bright = (1 + la + BLOOM_THRESHOLD) / float(hue @ REC601)
    cap = min(1.0, min(x / exposure(la), bright) / LIGHT_SUN)
    if bloom:
        # Section 9. Evaluate the bound at unit peak for this hue. Both
        # diffuse maxima are homogeneous, so the scale is a peak albedo.
        peak601 = diffuse_peak(hue)
        if peak601 > la + BLOOM_THRESHOLD:
            cap = min(cap, float(_diffuse_scale(hue, peak601, la)))
    return cap


def _solve(t_lin: np.ndarray, light: float, la: float, iters: int, black=0.0) -> np.ndarray:
    if screen is _DEFAULT_SCREEN:
        from dsfforza import _accel

        fast = _accel.paint_solve(t_lin, light, la, iters, black, grade_lut())
        if fast is not None:
            return fast
    # Split the linear swatch into its neutral component and RGB differences.
    # Only the neutral component must clear the grade's black point. Start the
    # inverse with the signal above black, so black stays at the numerical floor.
    neutral = t_lin.min()
    t_lin = (t_lin - neutral) + np.maximum(neutral, black)
    a = np.clip((t_lin - black) / max(light, 1e-3), 1e-4, 1)
    for _ in range(iters):
        s = screen(light * a, la)
        s_lin = np.where(s <= 0.04045, s / 12.92, ((s + 0.055) / 1.055) ** 2.4)
        a = np.clip(a * ((t_lin + 1e-4) / (s_lin + 1e-4)) ** 0.7, 1e-4, 1)
    return a


def _solve_bounded(t_lin: np.ndarray, light: float, la: float, iters: int, black, *, bloom: bool) -> np.ndarray:
    a = _solve(t_lin, light, la, iters, black)
    cap = knee(a, la, bloom=bloom)
    # _solve clamps channels to 1. At that bound we must still search for a dimmer
    # target, or clipped whites would bypass the hue-dependent cap.
    if a.max() < cap:
        return a
    lo, hi = 0.0, 1.0
    best = a * cap / a.max()
    for _ in range(14):
        k = (lo + hi) / 2
        b = _solve(t_lin * k, light, la, iters, black)
        if b.max() < knee(b, la, bloom=bloom):
            lo, best = k, b
        else:
            hi = k
    # The last accepted hue lies just inside the knee. Use the analytic
    # limit on that ray so adjacent clipped neutrals share the same peak
    # irrespective of the bisection's final step.
    return best * (knee(best, la, bloom=True) / best.max()) if bloom else best


def _compute_highlight_bounds(light: float, la: float) -> tuple[float, float]:
    """(Y_onset, W_ref): ClearDay neutral display-linear luminance on `light` at
    0CFF7616 bright-pass onset (diffuse_peak == la + BLOOM_THRESHOLD) and at the
    uniform-field Reinhard white point (section 9). Both follow directly from
    the active grade LUT and ClearDay's post-processing shaders (zero fitting)."""
    black = grade_lut()[0, 0, 0]
    onset = la + BLOOM_THRESHOLD
    lo, hi = 0.0, 1.0
    for _ in range(32):
        mid = (lo + hi) / 2
        a = _solve(np.full(3, mid), light, la, 60, black)
        if diffuse_peak(a, luma=REC601) < onset:
            lo = mid
        else:
            hi = mid
    y_onset = (lo + hi) / 2
    a_white = _solve_bounded(np.ones(3), light, la, 60, black, bloom=True)
    w_ref = float(grade3d(tonemap(light * a_white, exposure(la))).mean())
    return y_onset, w_ref


@functools.cache
def _highlight_bounds_cached(light: float, la: float) -> tuple[float, float]:
    return _compute_highlight_bounds(light, la)


def highlight_bounds(light: float = LIGHT_REF, la: float = LA_REF) -> tuple[float, float]:
    """ClearDay neutral display-linear (Y_onset, W_ref) for the active grade LUT."""
    if grade_lut is not _DEFAULT_GRADE_LUT:
        return _compute_highlight_bounds(light, la)
    _sync_grade_cache()
    return _highlight_bounds_cached(light, la)


def _bloom_target(t_lin: np.ndarray, light: float, la: float) -> np.ndarray:
    """Map source linear luminance above ClearDay bright-pass onset [Y_onset, 1]
    affinely onto ClearDay's bloom-bounded headroom [Y_onset, W_ref], preserving
    linear RGB ratios (hue). Below Y_onset the bright pass is inactive and the
    target is unchanged (paint-re.md section 9, #810)."""
    y_onset, w_ref = highlight_bounds(light, la)
    y = float(t_lin @ REC709)
    if y <= y_onset or y_onset >= 1.0 or w_ref <= y_onset:
        return t_lin
    y_tgt = y_onset + (y - y_onset) * (w_ref - y_onset) / (1.0 - y_onset)
    return t_lin * (y_tgt / y)


def albedo_for(
    srgb, light: float = LIGHT_REF, la: float = LA_REF, iters: int = 60, *, relative: bool = True, bloom: bool = False
) -> np.ndarray:
    """Solve for pre-coat albedo through exposure, Reinhard, grade and sRGB.

    Preserve the swatch's linear RGB differences above grade black (section 8).
    Layered finishes keep the absolute target from section 7 (relative=False).
    With bloom=True, map highlights above ClearDay's 0CFF7616 bright-pass onset
    into the uniform-field Reinhard headroom [Y_onset, W_ref] before solving so
    light finishes stay distinct without exceeding Reinhard white (#810).
    For targets beyond the knee, search for a dimmer swatch in linear light.
    """
    target = np.asarray(srgb, np.float64)
    t_lin = np.where(target <= 0.04045, target / 12.92, ((target + 0.055) / 1.055) ** 2.4)
    if bloom:
        t_lin = _bloom_target(t_lin, light, la)
    black = grade_lut()[0, 0, 0] if relative else 0.0
    return _solve_bounded(t_lin, light, la, iters, black, bloom=bloom)


@functools.cache
def _swatch_albedo_cached(rgb: tuple[int, int, int], *, relative: bool) -> tuple[float, float, float]:
    return tuple(round(float(x), 5) for x in albedo_for(np.array(rgb) / 255, relative=relative))


def swatch_albedo(rgb: tuple[int, int, int], *, relative: bool = True) -> tuple[float, float, float]:
    """albedo_for of an sRGB byte swatch, rounded to the palette's precision."""
    if grade_lut is not _DEFAULT_GRADE_LUT:
        return tuple(round(float(x), 5) for x in albedo_for(np.array(rgb) / 255, relative=relative))
    _sync_grade_cache()
    return _swatch_albedo_cached(rgb, relative=relative)


swatch_albedo.cache_clear = _swatch_albedo_cached.cache_clear  # type: ignore[attr-defined]
swatch_albedo.cache_info = _swatch_albedo_cached.cache_info  # type: ignore[attr-defined]


# --- Forza's clear coat ----------------------------------------------------------------

# The `body` technique's parameters the mapping reads, from media/cars/Shared.zip
# ShaderSettings (FH1 and FM4 alike; paint-re.md, "What a Forza colour draws with"):
# Normal.xml for every colour, Metallic.xml over it when Combo_Colors.Metallic is 1.
FORZA_BODY = {"PaintScale": 1.0, "SpecularAmount2": 0.0, "SpecularPower2": 4.0}
FORZA_BODY |= {"SpecularAmount3": 0.0, "SpecularPower3": 2.0, "FresnelScalar": 0.9, "FresnelIndex": 1.55}
FORZA_METALLIC_BODY = {"PaintScale": 0.5, "SpecularAmount2": 7.0, "SpecularPower2": 6.0}
FORZA_METALLIC_BODY |= {"SpecularAmount3": 6.0, "SpecularPower3": 4.0}

# g_hCustomReflectionAmount for Forza's FresnelScalar 0.9: DSF's reflection is 0.042 x the
# amount facing the camera and 0.85 x at grazing, Forza's clear coat (Schlick, FresnelIndex
# 1.55, times FresnelScalar and reflectionScaler, 1.0 in both games: RE round 3b, #379) 0.042
# and 0.9: 1.0 matches both ends. Vanilla has 0.5 on 917 of 946 entries.
REFLECTION = 1.0
# GPCH 26 reflection curve constants (research/paint-re.md sections 1-2):
# specMask from the sRGB-decoded (255, 198, 255) atlas paint block, g_fTexMul2.z = 3,
# g_fCubemapFresnelMin = 0.025, g_hReflectionFresnelBias = -0.5.
_DSF_SPEC_MASK = srgb_to_linear(198 / 255)
_DSF_REFL_SCALE = _DSF_SPEC_MASK * 3.0
_DSF_REFL_MIN = 0.025
_DSF_REFL_BIAS = -0.5
# Numeric positive search bracket for custom_fresnel_power (matching two_tone_power's
# 0.02 lower bound; GPCH 26 pow_sat_pp accepts any positive finite float).
_CUSTOM_FRESNEL_POWER_RANGE = (0.02, 4.0)

# ClearDay GPCH 26 lighting (research/paint-re.md sections 1-2; specMask 0.565 from the
# sRGB-decoded (255, 198, 255) atlas paint block).
_DSF_SUN_DIR = np.array([0.25, 0.76, -0.60])
_DSF_SUN_DIR = _DSF_SUN_DIR / np.linalg.norm(_DSF_SUN_DIR)
_DSF_SPEC_DIR = np.array([0.384, 0.768, -0.512])
_DSF_SPEC_DIR = _DSF_SPEC_DIR / np.linalg.norm(_DSF_SPEC_DIR)
_DSF_AMB_AXIS = np.array([0.25, 0.76, 0.60])
_DSF_AMB_AXIS = _DSF_AMB_AXIS / np.linalg.norm(_DSF_AMB_AXIS)
_DSF_SUN_LUM = float(np.array([3.0, 2.923, 2.554]) @ REC709)
_DSF_SPEC_RGB = 0.565 * np.array([40.0, 39.125, 30.194])
_DSF_SPEC_LUM = float(_DSF_SPEC_RGB @ REC709)
_DSF_AMB_MID = float(np.array([0.454, 0.517, 0.600]) @ REC709)
_DSF_AMB_HALF = float(np.array([0.147, 0.170, 0.200]) @ REC709)

# Forza outdoor directional sun luminance (shDirectionalColour . REC709; research/paint-re.md
# section 7): FM4's 24 outdoor race tracks (.sh probes: iblSunColor * iblDirectScale) have
# median 0.600 (mean 0.610, range 0.539..0.650); FH1 Colorado TimeOfDayA.xml (SunColor *
# SunColorMult) gives 0.601 at 15:00 (sun_y 0.760, matching ClearDay's 0.760), 0.592 at 12:00,
# minute-sampled 10:00..16:00 median 0.597, and minute peak 0.661 at 13:42. On the tested LOD 1
# body meshes across 12 headings at ClearDay sun elevation, D . REC709 < 0.694 < 1 even at
# the 13:42 peak, so B2 = SpecularAmount2 * FORZA_SUN_LUM * (R.L)^p2 * D cancels vertex SH d,
# SHBTransitionLo/Hi (0.2/0.8), and PaintScale identically in the tested outdoor domain.
FORZA_SUN_LUM = 0.60
_DSF_SPEC_DOT_FLOOR = 1e-4  # GPCH 26 (761B0520) clamps R.E with max(dot, 1e-4) before pow
_LOBE_NORMALS, _LOBE_VIEWS = 256, 64
_LOBE_POWERS = np.geomspace(0.25, 128.0, 200)


def _fib_hemisphere(n: int) -> np.ndarray:
    """Deterministic upper-hemisphere unit directions (y >= 0) via Fibonacci lattice."""
    i = np.arange(n, dtype=np.float64)
    y = (i + 0.5) / n
    r = np.sqrt(np.maximum(0.0, 1.0 - y * y))
    phi = np.pi * (3.0 - 5.0**0.5) * i
    return np.stack([r * np.cos(phi), y, r * np.sin(phi)], axis=-1)


@functools.cache
def _lobe_basis() -> tuple[np.ndarray, ...]:
    """Precomputed sunlit upper-hemisphere (N, E) basis for projecting Forza's B2 + B3 lobes
    onto DSF's single sun-aligned second-specular lobe (research/paint-re.md section 7)."""
    n_base = _fib_hemisphere(_LOBE_NORMALS)
    e_base = _fib_hemisphere(_LOBE_VIEWS)
    n = np.repeat(n_base, _LOBE_VIEWS, axis=0)
    e = np.tile(e_base, (_LOBE_NORMALS, 1))
    ndv = np.sum(n * e, axis=-1)
    ndl = n @ _DSF_SUN_DIR
    # Visible (N.E > 0) and sunlit (N.L_sun > 0; geometric sunlit filter approximating GPCH 26's
    # dirAmount = shadow * (1 + g_vDirectionalOcclusionAmount * (ao - 1)), which zeroes the
    # shadow side and scales by AO). Neutral-sky H.r ~ H_lum is assumed for B3 (supported by
    # FH1 midday CarHLColourTop; FM4 .sh probes are slightly tinted).
    keep = (ndv > 0.0) & (ndl > 0.0)
    n, e, w, ndl = n[keep], e[keep], ndv[keep], ndl[keep]
    r = 2.0 * w[:, None] * n - e
    rdl = np.clip(r @ _DSF_SPEC_DIR, 0.0, 1.0)
    dsf_rdl = np.maximum(rdl, _DSF_SPEC_DOT_FLOOR)
    ry = np.clip(r[:, 1], 0.0, 1.0)
    dir_lum = ndl * _DSF_SUN_LUM
    amb_lum = _DSF_AMB_MID + (n @ _DSF_AMB_AXIS) * _DSF_AMB_HALF
    g = _DSF_SPEC_LUM * (dsf_rdl[:, None] ** _LOBE_POWERS[None, :])
    wg = w[:, None] * g
    denom = np.sum(wg * g, axis=0)
    return dir_lum, amb_lum, rdl, ry, wg, denom


@functools.cache
def broad_lobe(amount2: float, power2: float, amount3: float, power3: float) -> tuple[float, float]:
    """DSF (g_hSecondSpecularIntensity, g_hSecondSpecularPower) whose single sun lobe
    s2i * specMask * s_LightSpecularColour * max(R.L_spec, 1e-4)^s2p best matches Forza's broad
    highlights B2 + B3 in ClearDay lighting over visible sunlit upper-hemisphere pairs
    (N.E-weighted L2 projection; research/paint-re.md section 7)."""
    if not all(math.isfinite(x) for x in (amount2, power2, amount3, power3)):
        raise ValueError(f"broad_lobe parameters must be finite: {(amount2, power2, amount3, power3)}")
    if amount2 <= 0.0 and amount3 <= 0.0:
        return 0.0, float(power2)
    dir_lum, amb_lum, rdl, ry, wg, denom = _lobe_basis()
    target = np.zeros_like(dir_lum)
    if amount2 > 0.0:
        target = target + amount2 * FORZA_SUN_LUM * dir_lum * (rdl ** max(power2, 0.0))
    if amount3 > 0.0:
        target = target + amount3 * amb_lum * (ry ** max(power3, 0.0))
    num = target @ wg
    scales = num / denom
    best = int(np.argmax(scales * num))
    return float(scales[best]), float(_LOBE_POWERS[best])


def body_settings(colour: ForzaColour) -> dict:
    """The colour's `body` parameters, layered as Forza layers them: Normal.xml, Metallic.xml
    for a metallic colour, the colour's own file."""
    return FORZA_BODY | (FORZA_METALLIC_BODY if colour.metallic else {}) | colour.body


# Forza's two-tone (TwoToneScale > 0: the TVR Sagaris's flip colours) mixes the paint toward
# TwoToneColor by TwoToneScale x sat(N.E + TwoToneBias)^TwoTonePower: toward the second colour
# facing the camera (the body pixel shader run in tools/re/xenos.py: the weight is
# (N.E + bias)^power, (0.99)^28 = 0.755 at N.E 0.98). DSF's fresnel mixes colour 2 toward
# colour 3 by (1 - N.E)^power, toward the edges: colour 2 takes the facing mix, colour 3 the
# swatch, and the power is fitted to Forza's curve over the projected area.
def two_tone_power(power: float, bias: float) -> float:
    """DSF g_fresnelpower whose (1 - N.E)^p best follows 1 - sat(N.E + bias)^power."""
    ndv = np.array(_AREA_NDV)
    want = 1 - np.clip(ndv + bias, 0, 1) ** power
    return float(min(np.geomspace(0.02, 20, 300), key=lambda q: float(np.sum(ndv * ((1 - ndv) ** q - want) ** 2))))


def _integral_1mx_xk(a: float, b: float, k: float) -> float:
    """Exact integral_a^b (1 - x) * x^k dx for 0 <= a <= b <= 1 and k >= 0."""
    return (b ** (k + 1.0) - a ** (k + 1.0)) / (k + 1.0) - (b ** (k + 2.0) - a ** (k + 2.0)) / (k + 2.0)


@functools.cache
def custom_fresnel_power(index: float) -> float:
    """DSF g_hCustomFresnelPower in the numeric positive search bracket [0.02, 4.0]
    whose GPCH 26 reflection curve 0.5647115 * 3 * max(0.025, (1 - mu)^p - 0.5) best
    matches Forza's Schlick clearcoat 0.9 * (F0(index) + (1 - F0(index)) * (1 - mu)^5)
    in N.E-weighted L2 over mu in [0, 1] (research/paint-re.md section 9). For
    0 < FresnelScalar <= 1, FresnelScalar / 0.9 scales both sides identically and
    cancels out (at FresnelScalar == 0, reflection is zero regardless of power)."""
    if not math.isfinite(index):
        raise ValueError(f"FresnelIndex must be finite: {index}")
    if index <= 0.0:
        return 1.0
    f0 = ((index - 1.0) / (index + 1.0)) ** 2
    a = _DSF_REFL_SCALE
    b = FORZA_BODY["FresnelScalar"]
    c0 = b * f0
    c5 = b * (1.0 - f0)
    knee_x = _DSF_REFL_MIN - _DSF_REFL_BIAS
    u0 = a * _DSF_REFL_MIN - c0
    u1 = a * _DSF_REFL_BIAS - c0

    def loss(p: float) -> float:
        # Substitute x = 1 - mu; kink at x0 = 0.525^(1/p). Piecewise polynomial in x.
        x0 = knee_x ** (1.0 / p)
        lo_part = (
            u0 * u0 * _integral_1mx_xk(0.0, x0, 0.0)
            - 2.0 * u0 * c5 * _integral_1mx_xk(0.0, x0, 5.0)
            + c5 * c5 * _integral_1mx_xk(0.0, x0, 10.0)
        )
        hi_part = (
            a * a * _integral_1mx_xk(x0, 1.0, 2.0 * p)
            + u1 * u1 * _integral_1mx_xk(x0, 1.0, 0.0)
            + c5 * c5 * _integral_1mx_xk(x0, 1.0, 10.0)
            + 2.0 * a * u1 * _integral_1mx_xk(x0, 1.0, p)
            - 2.0 * a * c5 * _integral_1mx_xk(x0, 1.0, p + 5.0)
            - 2.0 * u1 * c5 * _integral_1mx_xk(x0, 1.0, 5.0)
        )
        return lo_part + hi_part

    lo, hi = _CUSTOM_FRESNEL_POWER_RANGE
    phi = (5.0**0.5 - 1.0) / 2.0
    c = hi - phi * (hi - lo)
    d = lo + phi * (hi - lo)
    fc, fd = loss(c), loss(d)
    for _ in range(64):
        if fc < fd:
            hi, d, fd = d, c, fc
            c = hi - phi * (hi - lo)
            fc = loss(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + phi * (hi - lo)
            fd = loss(d)
    best = 0.5 * (lo + hi)
    return min((_CUSTOM_FRESNEL_POWER_RANGE[0], best, _CUSTOM_FRESNEL_POWER_RANGE[1]), key=loss)


def clear_coat(body: dict[str, float]) -> dict[str, float]:
    """The palette's reflection and second specular for Forza `body` parameters."""
    # PaintScale multiplies diffuse (D + H) and both broad terms (B2 + B3) equally in the
    # body shaders (FH1 0x7a3e8, FM4 0x16600), so it cancels out of the highlight ratio.
    sheen, sheen_power = broad_lobe(
        body["SpecularAmount2"],
        body["SpecularPower2"],
        body["SpecularAmount3"],
        body["SpecularPower3"],
    )
    return {
        "g_hCustomFresnelPower": round(custom_fresnel_power(body["FresnelIndex"]), 3),
        "g_hCustomReflectionAmount": REFLECTION * body["FresnelScalar"] / FORZA_BODY["FresnelScalar"],
        "g_hSecondSpecularIntensity": round(sheen, 4),
        "g_hSecondSpecularPower": round(sheen_power, 3),
    }


def sheen_knee(a, la: float = LA_REF) -> float:
    """Largest g_hSecondSpecularIntensity before the sun-facing broad-lobe peak
    (LIGHT_SUN * A + s2i * specMask * s_LightSpecularColour * A) saturates ClearDay's
    0CFF7616 bright pass at Y601 = 1 + La + BLOOM_THRESHOLD (paint-re.md section 7)."""
    a = np.asarray(a, np.float64)
    y_spec = float((_DSF_SPEC_RGB * a) @ REC601)
    if y_spec <= 0.0:
        return math.inf
    y_sun = LIGHT_SUN * float(a @ REC601)
    return max(0.0, (1.0 + la + BLOOM_THRESHOLD - y_sun) / y_spec)


def diffuse_peak(albedo, *, luma=REC601) -> float | np.ndarray:
    """Maximum ClearDay diffuse luminance before the coat, at AO = PSSM = 1.

    GPCH 26 c5, c11 and c12 (paint-re.md sections 2, 8 and tools/re/paint_model.py).
    On the lit hemisphere Y = mid + N dot (sun * L + half * axis). The two axes
    have positive dot product, so the maximising normal is on that hemisphere.
    """
    weights = luma * albedo
    mid = weights @ (0.4541, 0.5171, 0.6)
    half = weights @ (0.1474, 0.1702, 0.2)
    sun = weights @ (3.0, 2.922901, 2.553755)
    if np.ndim(mid) == 0:
        return float(mid + np.linalg.norm(sun * _DSF_SUN_DIR + half * _DSF_AMB_AXIS))
    return mid + np.linalg.norm(sun[..., None] * _DSF_SUN_DIR + half[..., None] * _DSF_AMB_AXIS, axis=-1)


def _diffuse_scale(base: np.ndarray, peak: float | np.ndarray, la: float = LA_REF) -> float | np.ndarray:
    """Keep a broad patch of pigment below Reinhard white after its own bloom.

    At scale s, below bright-pass saturation, alpha = 1 - onset / (s * Y601)
    above onset, zero below. So after bloom, Y709 <= peak709 * (s * (1 + gain)
    - gain * onset / peak601) on the active branch. Both maxima bound the
    same normal independently. See paint-re.md section 9.
    """
    onset = la + BLOOM_THRESHOLD
    white = WHITE / exposure(la)
    peak709 = diffuse_peak(base, luma=REC709)
    scale = (white / peak709 + BLOOM_GAIN * onset / peak) / (1 + BLOOM_GAIN)
    return np.minimum(1.0, np.minimum((1 + onset) / peak, scale))


def diffuse_scales(base: np.ndarray) -> np.ndarray:
    """Pigment multipliers for an (..., 3) array of linear RGB, before transmission."""
    base = np.asarray(base, dtype=np.float64)
    if base.ndim == 0 or base.shape[-1] != 3:
        raise ValueError("expected (..., 3) linear RGB")
    peak = np.asarray(diffuse_peak(base))
    active = peak > LA_REF + BLOOM_THRESHOLD
    result = np.ones_like(peak)
    result[active] = _diffuse_scale(base[active], peak[active])
    return result


@functools.cache
def _bounded_swatch_cached(rgb: tuple[int, int, int], *, relative: bool) -> tuple[float, float, float]:
    return tuple(map(float, albedo_for(np.array(rgb) / 255, relative=relative, bloom=True)))


def _bounded_swatch(rgb: tuple[int, int, int], *, relative: bool = True) -> tuple[float, float, float]:
    if grade_lut is not _DEFAULT_GRADE_LUT:
        return tuple(map(float, albedo_for(np.array(rgb) / 255, relative=relative, bloom=True)))
    _sync_grade_cache()
    return _bounded_swatch_cached(rgb, relative=relative)


_bounded_swatch.cache_clear = _bounded_swatch_cached.cache_clear  # type: ignore[attr-defined]
_bounded_swatch.cache_info = _bounded_swatch_cached.cache_info  # type: ignore[attr-defined]


def _needs_bloom_map(albedo: np.ndarray, rgb: tuple[int, int, int]) -> bool:
    """True when the swatch enters ClearDay's bright-pass highlight range or
    its pre-bloom diffuse peak exceeds Reinhard white after 6-pass bloom."""
    y_onset, _ = highlight_bounds()
    y_src = float(np.array([srgb_to_linear(c / 255) for c in rgb]) @ REC709)
    if y_src > y_onset:
        return True
    peak = diffuse_peak(albedo)
    return peak > LA_REF + BLOOM_THRESHOLD and float(_diffuse_scale(albedo, peak)) < 1.0


def _transmitted_finish(albedo: tuple, body: dict, rgb: tuple[int, int, int]) -> tuple:
    """Encode Forza's Schlick transmission in the live tint and budget the
    broad lobe against the same unoccluded diffuse as the base (section 8)."""
    scalar, index = body["FresnelScalar"], body["FresnelIndex"]
    f0 = ((index - 1) / (index + 1)) ** 2
    peak = diffuse_peak(albedo)
    ceiling = 1 + LA_REF + BLOOM_THRESHOLD
    base = np.asarray(albedo)
    # Keep the section 8 broad-lobe budget on the original pigment. Both
    # diffuse and broad sheen multiply the live tint. Changing the hue
    # under the knee must not spend the reduction on a stronger highlight.
    # Like sheen_knee, zero pigment contributes no broad light at any intensity.
    y_spec = float((_DSF_SPEC_RGB * base) @ REC601)
    cap = max(0.0, ceiling - peak) / y_spec if y_spec > 0 else math.inf
    if _needs_bloom_map(base, rgb):
        # Map highlights above bright-pass onset into ClearDay's uniform-field
        # Reinhard headroom and solve through the grade so hues stay on ray (#810).
        base = np.asarray(_bounded_swatch(rgb, relative=True))
    # FH1 0x7a3e8 and FM4 0x16600: Schlick transmission. Both GPCH 14/26
    # and the decal shaders mix the two tints before lighting and broad sheen.
    return tuple(map(float, base)), tuple(map(float, base * (1 - scalar))), 5.0, f0, cap


def shade(colour: ForzaColour) -> dict:
    """Live palette for a factory finish. Keep the previous mapping where
    TwoToneScale or a saturating Fresnel needs another mix."""
    body = body_settings(colour)
    # FH1 0x7a3e8 and FM4 0x16600 apply clearcoat transmission (1 - fr) after
    # MetalColor blending, and paint.py does not use Tint3 for MetalColor when
    # TwoToneScale == 0. Allowing MetalScale > 0 (TwoToneScale == 0) to share
    # _transmitted_finish gives bright metallic whites (e.g. TOY_RAV4Sport_04 [0,1])
    # the same Schlick grazing transmission (paint-re.md section 9).
    single = not body.get("TwoToneScale") and 0 <= body["FresnelScalar"] <= 1 and body["FresnelIndex"] > 0
    rgb = tuple(colour.rgb)
    c2 = c3 = swatch_albedo(rgb, relative=single)
    power, bias = 10.0, 0.01
    scale = min(float(body.get("TwoToneScale", 0.0)), 1.0)
    coat = clear_coat(body)
    if single:
        c2, c3, power, bias, sheen_cap = _transmitted_finish(c2, body, rgb)
    elif scale > 0 and "TwoToneColor" in body:
        swatch = np.array([srgb_to_linear(c / 255) for c in colour.rgb])
        facing = swatch + scale * (np.array(body["TwoToneColor"][:3]) - swatch)
        c2 = tuple(round(float(x), 5) for x in albedo_for(encode_srgb(facing), relative=False))
        power, bias = round(two_tone_power(body.get("TwoTonePower", 1.0), body.get("TwoToneBias", 0.0)), 3), 0.0
        sheen_cap = min(sheen_knee(c2), sheen_knee(c3))
    else:
        sheen_cap = sheen_knee(c2)
        if _needs_bloom_map(np.asarray(c2), rgb):
            c2 = c3 = _bounded_swatch(rgb, relative=False)
    if coat["g_hSecondSpecularIntensity"] > sheen_cap:
        coat["g_hSecondSpecularIntensity"] = round(sheen_cap, 4)
    return {
        "g_vec4TintColour1_Alpha": tint1(
            metallic=colour.metallic,
            stripe=None if colour.stripe is None else tuple(srgb_to_linear(c / 255) for c in colour.stripe),
        ),
        "g_vec3TintColour2": c2 + (1.0,),
        "g_vec3TintColour3": c3 + (1.0 + float(colour.base_index),),
        "g_fresnelpower": power,
        "g_fresnelbias": bias,
        **coat,
    }


def shows(params: dict, light: float = LIGHT_REF) -> tuple[int, int, int]:
    """sRGB bytes an entry shows on a panel lit `light` x its albedo (apparent)."""
    return tuple(int(round(255 * v)) for v in screen(light * np.array(apparent(params))))


# --- installing -----------------------------------------------------------------------


def _stream_grade_context(stream):
    """If no game grade is active yet, try locating SfxMisc.fchunk beside stream's game folder."""
    if grade_lut is _DEFAULT_GRADE_LUT and grade_source() != "game":
        name = getattr(stream, "name", None)
        if isinstance(name, (str, os.PathLike)):
            found = find_grade_file(name)
            if found is not None:
                return use_grade(found)
    return contextlib.nullcontext()


def install(stream, full: Entry, colours: list[ForzaColour], nonr_limit: int | None = None) -> dict:
    """Replace the full entry's palette with the Forza colours (up to
    MAX_COLOURS, fewer if NONR would outgrow nonr_limit). The host's first
    SPSP is the template for the chunk layout; every MARP gets an explicit
    payload. Returns a report."""
    spss = palette_set(stream, full)
    if spss is None or not colours:
        return {"installed": 0, "reason": "no palette set" if spss is None else "no Forza colours"}
    template = spss.children[0]
    host_count = len(spss.children)
    built = []
    with _stream_grade_context(stream):
        active_grade = grade_source() if grade_lut is _DEFAULT_GRADE_LUT else "custom"
        picked = pick_colours(colours)
        bases = active_base_textures(picked)
        for colour in picked:
            params = shade(colour)
            spsp = copy.deepcopy(template)
            for p in spsp.children:
                if p.tag != "MARP":
                    continue
                data = _current(stream, p)
                name = parse_marp(data)[0]
                p.payload = set_marp(data, params[name]) if name in params else data
            built.append((colour, params, spsp))
        nonr = child(full, "NONR")
        while True:
            spss.children = [b[2] for b in built]
            if nonr_limit is None or entry_size(nonr) <= nonr_limit or len(built) <= 1:
                break
            built.pop()
        return {
            "installed": len(built),
            "host_count": host_count,
            "nonr": entry_size(nonr),
            "grade": active_grade,
            **({"base_textures": bases} if bases else {}),
            "colours": [
                {
                    "sequence": c.sequence,
                    **(
                        {
                            "ordinal": c.ordinal,
                            "base_texture": c.base_texture,
                            "atlas_matches": c.atlas_matches,
                            "has_race_livery": c.has_race_livery,
                        }
                        if c.ordinal is not None
                        else {}
                    ),
                    **({"base_index": c.base_index} if bases else {}),
                    "rgb": "#{:02x}{:02x}{:02x}".format(*c.rgb),
                    "metallic": c.metallic,
                    **({"stripe": "#{:02x}{:02x}{:02x}".format(*c.stripe)} if c.stripe else {}),
                    "class": c.colour_class,
                    "colour2": [round(x, 3) for x in p["g_vec3TintColour2"][:3]],
                    "colour3": [round(x, 3) for x in p["g_vec3TintColour3"][:3]],
                    "reflection": p["g_hCustomReflectionAmount"],
                    "sheen": [p["g_hSecondSpecularIntensity"], p["g_hSecondSpecularPower"]],
                    "shows": "#{:02x}{:02x}{:02x}".format(*shows(p)),
                }
                for c, p, _ in built
            ],
        }


def find_gamedb(car_folder: Path) -> Path | None:
    """out/cache/<game>/gamedb.slt next to an extracted car folder (FM4's with the DLC packs'
    rows when written: fm4_dlc.beside)."""
    from dsfforza.build import fm4_dlc

    candidate = fm4_dlc.beside(car_folder)
    return candidate if candidate.exists() else None


# --- survey -----------------------------------------------------------------------------


def _lab(srgb8) -> np.ndarray:
    """CIELAB (D65) of sRGB bytes (..., 3)."""
    c = np.asarray(srgb8, np.float64) / 255
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = lin @ np.array([[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]])
    t = xyz / np.array([0.95047, 1.0, 1.08883])
    f = np.where(t > (6 / 29) ** 3, np.cbrt(t), t / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def colour_group(rgb) -> str:
    """black, grey, white or the hue of a swatch (sRGB bytes)."""
    lab = _lab(rgb)
    chroma = float(np.hypot(lab[1], lab[2]))
    if chroma < 12:
        return "black" if lab[0] < 25 else "white" if lab[0] > 85 else "grey"
    hue = float(np.degrees(np.arctan2(lab[2], lab[1]))) % 360
    for limit, name in ((50, "red"), (80, "orange"), (110, "yellow"), (200, "green"), (315, "blue"), (350, "purple")):
        if hue < limit:
            return name
    return "red"


def survey_entry(colour: ForzaColour, params: dict) -> dict:
    """What an entry shows against its swatch: the median sunlit panel (dE76), and how
    much a panel facing the sun shows over it (L*; 0 = the body's shading flattened)."""
    ref, sun = shows(params), shows(params, LIGHT_SUN)
    lab = _lab([colour.rgb, ref, sun])
    return {
        "rgb": "#{:02x}{:02x}{:02x}".format(*colour.rgb),
        "group": colour_group(colour.rgb),
        "shows": "#{:02x}{:02x}{:02x}".format(*ref),
        "dE": round(float(np.linalg.norm(lab[1] - lab[0])), 2),
        "dL": round(float(lab[1][0] - lab[0][0]), 2),
        "sun_gain": round(float(lab[2][0] - lab[1][0]), 2),
        "reflection": params.get("g_hCustomReflectionAmount"),
    }


def build_palettes(build: Path) -> dict[str, list[dict]]:
    """{media: palette entries} of a build's cars (work/<media>.json spool IDs)."""
    from dsfforza.formats import upvh as uv
    from dsfforza.formats.chnk import read_chunk

    ids = {}
    for p in (Path(build) / "work").glob("*.json"):
        if p.name.endswith((".job.json", ".fp.json")):
            continue
        rep = json.loads(p.read_text(encoding="utf-8"))
        if rep.get("ok") and rep.get("spool_id") is not None:
            ids[rep["media"]] = rep["spool_id"]
    out = {}
    with (Path(build) / "dngvehicles.sp").open("rb") as stream:
        root = read_chunk(stream, 0)
        for media, sid in ids.items():
            found = uv.entries_for(stream, root.entries, sid, None)
            spss = palette_set(stream, found[0]) if found else None
            out[media] = [spsp_params(stream, e) for e in spss.children] if spss else []
    return out


def survey(cars: list[str], cache: Path, build: Path | None = None) -> dict:
    """Per roster colour, what its entry shows against Forza's swatch: from this code
    (shade) or from a build's palettes (--build: the entries it holds, in pick_colours
    order)."""
    from dsfforza.build import fm4_dlc

    games = ("fh1", "fm4")
    palettes = build_palettes(build) if build else None
    rows = []
    for media in cars:
        name, _, game = media.partition("@")
        # (gamedb, car folder) per game: the gamedb beside the folder (FM4's with the DLC rows)
        pairs = [(fm4_dlc.beside(cache / g / name), cache / g / name) for g in ([game] if game else games)]
        found = [pair for pair in pairs if pair[1].is_dir()]
        pairs = pairs if game else found[:1] or pairs
        colours = pick_colours(next((c for db, folder in pairs if (c := forza_colours(db, name, folder))), []))
        entries = [shade(c) for c in colours] if palettes is None else palettes.get(name, [])
        for colour, params in zip(colours, entries):
            rows.append({"car": name, "metallic": colour.metallic, **survey_entry(colour, params)})

    def stats(sel):
        de = np.array([r["dE"] for r in sel]) if sel else np.zeros(1)
        gain = np.array([r["sun_gain"] for r in sel]) if sel else np.zeros(1)
        return {
            "entries": len(sel),
            "dE_median": round(float(np.median(de)), 1),
            "dE_p90": round(float(np.percentile(de, 90)), 1),
            "dE_over_10": int((de > 10).sum()),
            "dL_median": round(float(np.median([r["dL"] for r in sel])) if sel else 0.0, 1),
            "flat": int((gain < 1).sum()),
        }

    groups = sorted({r["group"] for r in rows})
    return {
        "cars": len({r["car"] for r in rows}),
        "grade": grade_source() if grade_lut is _DEFAULT_GRADE_LUT else "custom",
        "all": stats(rows),
        "groups": {g: stats([r for r in rows if r["group"] == g]) for g in groups},
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("colours", help="a car's factory colours and the palette entry each gets")
    c.add_argument("gamedb", type=Path)
    c.add_argument("media")
    c.add_argument("--game", type=Path, default=None, help="DSF game folder or SfxMisc.fchunk (default: $DSF_GAME_DIR)")
    v = sub.add_parser("survey", help="what each roster colour's entry shows against Forza's swatch")
    v.add_argument("--list", type=Path, default=REPO / "tools" / "batches" / "all.txt")
    v.add_argument("--build", type=Path, default=None, help="a build's palettes instead of this code's")
    v.add_argument("--out", type=Path, default=None, help="the per-entry rows as JSON")
    v.add_argument("--game", type=Path, default=None, help="DSF game folder or SfxMisc.fchunk (default: $DSF_GAME_DIR)")
    p = sub.add_parser("palette", help="print a vehicle's palette")
    p.add_argument("archive", type=Path)
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--game", type=Path, default=None, help="DSF game folder or SfxMisc.fchunk (default: $DSF_GAME_DIR)")
    args = parser.parse_args(argv)

    grade_path = args.game or (args.archive if args.cmd == "palette" and grade_source() != "game" else None)
    with use_grade(grade_path) if grade_path else contextlib.nullcontext():
        if args.cmd == "palette":
            from dsfforza.formats import upvh as uv
            from dsfforza.formats.chnk import read_chunk

            with args.archive.open("rb") as stream:
                root = read_chunk(stream, 0)
                full = uv.entries_for(stream, root.entries, args.id, None)[0]
                spss = palette_set(stream, full)
                for n, spsp in enumerate(spss.children if spss else []):
                    q = spsp_params(stream, spsp)
                    print(
                        f"{n:2} shows #{'{:02x}{:02x}{:02x}'.format(*shows(q))} metallic {is_metallic(q)!s:5} "
                        f"c2 {tuple(round(x, 3) for x in q['g_vec3TintColour2'][:3])} "
                        f"c3 {tuple(round(x, 3) for x in q['g_vec3TintColour3'][:3])} power {q['g_fresnelpower']:.2f} "
                        f"refl {q.get('g_hCustomReflectionAmount', 0):.2f} sheen {q.get('g_hSecondSpecularIntensity', 0):.2f}"
                    )
            return
        if args.cmd == "survey":
            cars = [x.split("#")[0].strip() for x in args.list.read_text(encoding="utf-8").splitlines()]
            result = survey([c for c in cars if c], REPO / "out" / "cache", args.build)
            if args.out:
                args.out.write_text(json.dumps(result, indent=1))
            print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1))
            return
        for colour in pick_colours(forza_colours(args.gamedb, args.media, args.gamedb.parent / args.media)):
            q = shade(colour)
            print(
                f"{colour.sequence:2} #{'{:02x}{:02x}{:02x}'.format(*colour.rgb)} {'metallic' if colour.metallic else 'solid   '} "
                f"{colour.colour_class:8} shows #{'{:02x}{:02x}{:02x}'.format(*shows(q))} "
                f"(sun #{'{:02x}{:02x}{:02x}'.format(*shows(q, LIGHT_SUN))}) "
                f"c2 {tuple(round(x, 3) for x in q['g_vec3TintColour2'][:3])} "
                f"refl {q['g_hCustomReflectionAmount']:.2f} sheen {q['g_hSecondSpecularIntensity']:.2f} "
                f"power {q['g_hSecondSpecularPower']:.1f}"
            )


if __name__ == "__main__":
    sys.exit(main())
