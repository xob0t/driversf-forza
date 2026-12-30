"""Resolve what each Forza Horizon 1 car subsection samples: role, texture, UVs.

A carbin subsection's name is the name of its shader technique in
media/shaders/Cars/shaders_v16.fxobj (257 techniques; custom ones in
CustomCarShaders.xml). The carbin stores no texture binding: every car
technique samples one texture, `baseSampler`, which the game binds to one of
the car's two atlases depending on the technique (`damageSampler` and
`DamageLightsSampler` carry the damaged variants):

    nodamage.xds (+ damage.xds)        interior, badges, emblems, the colour
                                       swatches of procedural trims, and the
                                       body area (white, alpha 0: paint shows)
    Lights.xds   (+ damagelights.xds)  every lamp technique, lamp glass,
                                       reflectors; alpha is the glow mask

The main carbin's `wheel` section is the exception: its rim techniques sample
the car's own wheel.xds from the wheel archive media/wheels/<car>
(classify_wheel, family WHEEL).

lod0/cockpit carbins use the _LOD0 versions (nodamage_LOD0, lights_LOD0). The
cockpit carbin's cabin sections draw with the cockpit_<technique> shaders,
which sample interior_LOD0 (CockpitInteriorHiSampler) for every trim, dial and
label; only its outside sections (A-pillars, bonnet, mirrors) use nodamage_LOD0
(classify_cockpit; research/cockpit.md). Verified by drawing each technique's
UV triangles over the atlases (research/forza-materials.md).

UVs: atlas uv = raw * scale + offset with the subsection's m_UVOffsetScale
(x_off, x_scale, y_off, y_scale); no Y flip. Three kinds of transform:

    textured   footprint covers real atlas content
    swatch     footprint is a few texels wide: the technique takes one flat
               colour from the atlas (black, frame, bottom, plastic2, fogred...)
    tiling     scale far above 1 (tire 31, carbon_fiber 246): a global tiling
               texture of the shader (treadSampler, CarbonFiberSampler), not
               the car atlas; scale ~0 is the same (procedural)

    uv run dsff forza_materials out/fh1/NIS_370Z_10 [--lod 1] [--colours]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza.formats import carbin

# Roles, matching the DSF side's shared materials plus "textured".
PAINT, GLASS, TRIM, TYRE, TEXTURED, SKIP = "paint", "glass", "trim", "tyre", "textured", "skip"
# Exterior chrome (bumpers, window frames, drip rails...): DSF's shared chrome
# materials, as on vanilla cars (research/forza-materials.md, "Chrome trim").
CHROME = "chrome"
# Texture families (the atlas the technique's baseSampler is bound to).
NODAMAGE, LIGHTS = "nodamage", "lights"
BADGE2 = "badge2"  # Shared.zip textures.xml, Badge2Sampler in %CARFOLDER%
# Virtual family for native GPU lamp lenses/covers (detail_glass_*, lights_glass):
# backed by the untouched raw Forza Lights.xds so they pack into separate atlas
# rectangles with zero UV overlap against opaque LIGHTS off-state darkening.
LIGHTS_RAW = "lights#raw"
# Same source as LIGHTS_RAW, already sRGB (PC lens swatches and masks).
LIGHTS_FH4 = "lights#fh4"
# Cockpit carbins only: dial faces, needles, switch labels (interior_LOD0.xds;
# its alpha is the label cut-out mask).
INTERIOR = "interior"
# DriverEye-only FH4 badge artwork. The exterior can copy the entire
# shared scene atlas, including otherwise unused pixels.
CABIN_BADGES = "cockpit_badge.fh4"
# The wheel section's rim techniques (rim, chrome_rim, inner_rim, wheel_black,
# wheel_emblem...): the car's own wheel texture, wheel.xds in the wheel archive
# media/wheels/<car> (not in the car's zip; port_car.extract_wheel puts it in
# the car folder). It holds the spoke shading, centre cap logos and nuts; its
# alpha is a gloss mask on most cars, not a cut-out (classify_wheel).
WHEEL = "wheel"
# The wheel's speed-blur disc (forza2dsf.wheel_blur_section, research/wheels.md, "Speed
# blur"): one of Forza's spinning-wheel pictures from the wheel archive, the whole
# wheel face blurred round its axle. Its atlas slot is where the disc's texels go: drawn
# through a copy of DSF's shared GLOBAL_Wheel_Blur_SpokeDisc material, which reads the texel
# as grey (red), gloss (green) and coverage (blue), they are made from the converted rim
# spinning, not from the picture (dsf_materials.Texturing._wheel_blur_ramp).
WHEEL_BLUR = "wheel_blur"
# The synthetic subsection that carries the disc; its UV0 is in the blur picture.
WHEEL_BLUR_TECHNIQUE = "dsf_wheel_blur"

FAMILY_FILES = {
    # family: (main-carbin file, lod0/cockpit file, damaged pair)
    NODAMAGE: ("nodamage.xds", "nodamage_LOD0.xds", "damage.xds"),
    LIGHTS: ("Lights.xds", "lights_LOD0.xds", "damagelights.xds"),
    INTERIOR: ("interior_LOD0.xds", "interior_LOD0.xds", "interior_LOD0.xds"),
    BADGE2: ("badge2.xds",) * 3,
    WHEEL: ("wheel.xds", "wheel_LOD0.xds", "wheel.xds"),
    # wheel0..3.xds: the sharp face (alpha cut out between the spokes), then three
    # blur levels; wheel2 is the middle one (the spokes smeared, not yet gone).
    WHEEL_BLUR: ("wheel2.xds", "wheel2.xds", "wheel2.xds"),
}

# Exact technique names -> (role, family). Family is the atlas baseSampler
# reads, even for roles the DSF side renders untextured.
TECHNIQUES: dict[str, tuple[str, str | None]] = {}


def _add(role: str, family: str | None, names: str) -> None:
    for name in names.split():
        TECHNIQUES[name] = (role, family)


_add(PAINT, NODAMAGE, "body body_2 body_3 body_traffic cockpit_body headlight_paint numberplate_body")
_add(PAINT, LIGHTS, "lights_body")
_add(
    GLASS,
    NODAMAGE,
    "window window_2 window_traffic window_traffic_dark frontwindow frontwindow_2 "
    "inside_window cockpit_glass glass_2 red_glass",
)
# `glass` on FH1 cars is the clear headlight cover; its UVs land on the Lights atlas.
_add(GLASS, LIGHTS, "glass lights_glass")
_add(
    TRIM,
    NODAMAGE,
    "black frame bottom bottom_2 undercarriage misc engine cage rubber_trim rubber_trim_2 "
    "weatherstrip plastic plastic2 dullplastic embossed_plastic embossed_plastic2 mottled "
    "cloth cloth2 smooth_metal rubber matte matte_colors matte_colors2 bumper_frame "
    "black_glass black_glass_breakable race_kit_red "
    "carbon_fiber carbon_fiber2 carbon_fiber3 carbon_fiber_aniso grille1 grille1_alpha "
    "grille2 grille2_alpha defrost_lines mirrorLeft mirrorMiddle mirrorRight "
    "caliper rotor hub numberplate numplate scaling_text",
)
# Forza's chrome techniques (ChromeDiffuseScale 0.1, CubeScale 2 in the cars'
# ShaderSettings.xml: mostly cube-map reflection). As trim they drew in DSF's
# flat dark trim colour: the Mustang Boss 429's bumpers and window frames came
# out black.
_add(CHROME, NODAMAGE, "chrome chrome_2 chrome_3 chrome_bump badge_chrome")
_add(CHROME, LIGHTS, "lights_chrome")
_add(TEXTURED, BADGE2, "badge2")
_add(
    TEXTURED,
    NODAMAGE,
    "interior interior_banner badge stripe_badge "
    "cockpit_badge emblem brake_badge gauge_red gauge_needle gauge_emissive "
    "gauge_emissive_unshadowed",
)
_add(
    TEXTURED,
    LIGHTS,
    "head_light head_light2 tail_light tail_light_lod0 tail_light_on tail_light2 "
    "reverse_light reverse_light_lod0 white_brake textured_reflector reflector xenonhead "
    "hidhead oldhead fullbeam fogwhite fogred taillightst taillight2S brkreverse linred "
    "rinred indicator_left indicator_right drlwhite drlwhiteswitch drlred drlorange "
    "drlbrakered drlbrakeorange drlinlorange drlinrorange drlinlred drlinrred drlinlwhite "
    "drlinrwhite brinl brinr lindtailside rindtailside slorange slinlorange slinrorange "
    "detail_glass_red detail_glass_clear detail_glass_amber detail_glass_fh4 lights_gls_tail_light "
    "lights_gls_reverse_light lights_gls_indicator_left lights_gls_indicator_right "
    "lights_gls_hidhead lights_gls_oldhead lights_gls_taillightst lights_gls_taillight2S lights_gls_noemit",
)
# Synthetic plate sections (src/dsfforza/convert/plates.py): paint material, UVs on the
# shared atlas's plate (not a Forza technique).
_add(PAINT, None, "dsf_plate dsf_inner")  # dsf_inner: damage.split_exposed (panel undersides)
# Trim triangles on light artwork (trim_art.split_trim_art: the Alfa GTA's quadrifoglio
# badges are `misc` triangles on white and green texels): drawn through the atlas.
_add(TEXTURED, NODAMAGE, "dsf_trim_art")
_add(TEXTURED, LIGHTS, "dsf_trim_art_lights fh4_reflector")
_add(CHROME, NODAMAGE, "dsf_trim_metal")  # legacy bare-metal artwork: shared chrome
# Dark trims with detail (the Cougar Eliminator's grille bars) through the atlas, flat
# mid-grey ones as one colour cell (trim_art.classify_texels).
_add(TEXTURED, NODAMAGE, "dsf_trim_detail dsf_trim_grey")
# Flat dark trims with Forza's specular or reflection: a colour cell on a gloss material
# (trim_art.GLOSS_TECHNIQUE, dsf_materials.GLOSS_PREFIX).
_add(TEXTURED, NODAMAGE, "dsf_trim_gloss")
# trim_art names its subsections "<technique>@<scale>" when the Forza technique scales
# its texels (texel_scale): Texturing samples them from the scaled atlas.
SCALE_SUFFIX = "@"


# ... and "<technique>~<source>" with the Forza technique the triangles came from, whose
# gloss (gloss_params) they keep: "dsf_trim_detail@0.2~misc".
SOURCE_SUFFIX = "~"
# ... and legacy bare metal "<technique>#<grey>" with the grey of the
# shared chrome's texel it draws on (forza2dsf.chrome_uv): "dsf_trim_metal#156".
GREY_SUFFIX = "#"


def technique_scale(name: str) -> tuple[str, float]:
    """("dsf_trim_detail", 0.2) for "dsf_trim_detail@0.2" (and "dsf_trim_detail@0.2~misc");
    (name, 1.0) without a scale ("dsf_trim_metal" for "dsf_trim_metal#156")."""
    if name.startswith("dsf_") and SOURCE_SUFFIX in name:
        name = name.partition(SOURCE_SUFFIX)[0]
    if name.startswith("dsf_") and GREY_SUFFIX in name:
        name = name.partition(GREY_SUFFIX)[0]
    if SCALE_SUFFIX in name:
        base, _, scale = name.partition(SCALE_SUFFIX)
        try:
            return base, float(scale)
        except ValueError:
            pass
    return name, 1.0


def scale_key(scale: float) -> str:
    """Four-significant-digit scale shared by the classifier, material and atlas keys."""
    return f"{scale:.4g}"


def with_scale(technique: str, scale: float) -> str:
    return technique if scale == 1.0 else f"{technique}{SCALE_SUFFIX}{scale_key(scale)}"


def with_source(technique: str, source: str) -> str:
    return f"{technique}{SOURCE_SUFFIX}{source}"


def with_grey(technique: str, grey: int) -> str:
    return f"{technique}{GREY_SUFFIX}{grey}"


def with_colour(technique: str, rgba: tuple[int, int, int, int]) -> str:
    """Encode a derived procedural sRGB swatch colour into a dsf_* technique name:
    `dsf_trim_grey#616161` (with source: `dsf_trim_grey#616161~bumper_frame`)."""
    r, g, b = (max(0, min(255, int(c))) for c in rgba[:3])
    return f"{technique}{GREY_SUFFIX}{r:02x}{g:02x}{b:02x}"


def technique_colour(name: str) -> tuple[int, int, int, int] | None:
    """(97, 97, 97, 255) for `dsf_trim_grey#616161~bumper_frame`; None without a 6-hex RGB tag."""
    if not name.startswith("dsf_") or GREY_SUFFIX not in name:
        return None
    tag = name.partition(GREY_SUFFIX)[2].partition(SOURCE_SUFFIX)[0]
    if len(tag) != 6:
        return None
    try:
        return (int(tag[0:2], 16), int(tag[2:4], 16), int(tag[4:6], 16), 255)
    except ValueError:
        return None


def technique_grey(name: str) -> int | None:
    """156 for "dsf_trim_metal#156"; None without a grey."""
    if not name.startswith("dsf_") or GREY_SUFFIX not in name:
        return None
    tag = name.partition(GREY_SUFFIX)[2].partition(SOURCE_SUFFIX)[0]
    if len(tag) > 3:
        return None
    try:
        return int(tag)
    except ValueError:
        return None


def technique_source(name: str) -> str:
    """The Forza technique a subsection's triangles came from: "misc" for
    "dsf_trim_detail@0.2~misc", the name itself for Forza's own techniques."""
    if name.startswith("dsf_") and SOURCE_SUFFIX in name:
        return name.partition(SOURCE_SUFFIX)[2]
    return name


# A virtual display's screen and housing (cockpit.pod_display, a steering-wheel display
# moved onto the dash) and the dash scene's needles (cockpit.dash_needles): flat colour
# cells of the interior atlas, no Forza texture behind them.
_add(TRIM, None, "dsf_dial_display dsf_dial_bezel")
_add(TRIM, None, "dsf_needle")
# Confirmed-static (FH1 default.xex 0x82da0c58 at 0x82da0dd0..0x82da0f68, FM4 default.xex
# 0x828fa3b0 at 0x828fa4f0..0x828fa67c): on a car body model (CCarBodyModel, GetModelType() == 3,
# FH1 0x8309fb30 / FM4 0x82859198), any wheel-blur technique matched by IsWheelTechnique
# (FH1 0x82d92020, FM4 0x828ece18) fails the model-type == 1 check and is unconditionally
# replaced by CCarBodyModel::GetMissingTechnique() = "missing" (FH1 0x82db4568, FM4 0x8290ad30).
# Forza's `missing` pixel shader (FH1 0xf5490, FM4 0x1c9cc; identical microcode to `black`,
# sharing 0x1c9cc in FM4) computes SH_ambient * BlackColor(0.001) with oC0.w = alphaDirtAmount.x
# = 1.0 (opaque), with no baseSampler fetch and no blurRimGeomTexBlend: opaque flat dark trim.
# Actual wheel models (CTireModel, GetModelType() == 1) use classify_wheel(), which continues
# to skip every blur* technique as wheel motion blur (research/forza-materials.md, "Wheel blur
# techniques on body models (#431)").
BODY_WHEEL_BLUR_TECHNIQUES: frozenset[str] = frozenset(
    {
        "blur_lip",
        "blur_lip_v2",
        "blur_rim",
        "blur_rim_v2",
        "chrome_blur_lip",
        "chrome_blur_lip_v2",
        "chrome_blur_rim",
        "chrome_blur_rim_v2",
    }
)
_add(
    TRIM,
    None,
    "missing blur_lip blur_lip_V2 blur_rim blur_rim_V2 "
    "chrome_blur_lip chrome_blur_lip_V2 chrome_blur_rim chrome_blur_rim_V2",
)
# No unconditional binding. Only the native decal planners have the stock livery
# flag and atlas from the source car. Never read a cabin slot from interior_LOD0.
_add(SKIP, None, "liveryBadge")
_add(
    TYRE,
    None,
    "tire tire_V2 wheel_black tread sidewall rim rim_V2 chrome_rim chrome_rim_V2 outer_rim "
    "inner_rim inner_rim_V2 wheel_emblem wheel_emblem_V2 rim_bump_metal rim_bump_metal2",
)


# Techniques that cut out texels with alpha below one half (badge plates are
# drawn entirely from alpha-0 texels: only the emblem's letters show).
ALPHA_TESTED = {
    "emblem",
    "badge",
    "badge2",
    "stripe_badge",
    "liveryBadge",
    "cockpit_badge",
    "brake_badge",
    "wheel_emblem",
    "wheel_emblem_V2",
    "grille1_alpha",
    "grille2_alpha",
    "z_gauge_emissive_alpha",
}


def has_factory_livery(gamedb: Path | None, media: str, folder: Path | None = None) -> bool:
    """Can the car's available nodamage sheet(s) supply the stock livery for every factory colour?

    FM4 0x82407bbc..0x82407c0c loads HasRaceLivery == 1. Single-base cars use
    nodamage.tga directly; multi-base HasRaceLivery cars (KOE_Agera_11) enable
    the stock race shader once at least two of their factory sheets are present
    on disk (#1209). See research/forza-decal-re.md §10.
    """
    if gamedb is None:
        return False
    try:
        with closing(sqlite3.connect(Path(gamedb).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            bases = db.execute(
                "SELECT DISTINCT lower(trim(c.BaseTexture)) FROM Data_Car d JOIN Combo_Colors c ON c.Ordinal = d.Id "
                "WHERE d.MediaName = ? COLLATE NOCASE AND d.HasRaceLivery = 1",
                (media,),
            ).fetchall()
    except sqlite3.Error:
        return False
    if bases == [("nodamage.tga",)]:
        return True
    if folder is None or len(bases) <= 1:
        return False
    sheets = available_base_sheets(folder)
    if not sheets:
        return False
    present = sum(1 for (b,) in bases if b and f"{Path(b).stem.lower()}.xds" in sheets)
    return present >= 2


def triangle_max_alpha(atlas: tuple[int, int, bytearray], uvs) -> int:
    """Largest alpha among the atlas texels under a UV triangle's bounding box."""
    width, height, rgba = atlas
    xs = [min(width - 1, max(0, int(u * width))) for u, _ in uvs]
    ys = [min(height - 1, max(0, int(v * height))) for _, v in uvs]
    best = 0
    for y in range(min(ys), max(ys) + 1):
        row = rgba[(y * width + min(xs)) * 4 + 3 : (y * width + max(xs) + 1) * 4 : 4]
        best = max(best, *row)
    return best


# An alpha-tested triangle stays when at least this share of the texels inside it
# (and at least one) pass Forza's test (alpha >= 128). Emblem and label triangles
# of the 40 testdrive cars keep 20 to 100% of theirs; the F-150 Raptor's
# stripe_badge mud-splash triangles, which its nodamage atlas hides (alpha 0
# under all of them; the graphic is in nodamagestripe.xds, the texture of every
# other factory colour), have at most 1 stray texel in 280.
ALPHA_KEEP_SHARE = 0.01


def triangle_alpha_cut(atlas: tuple[int, int, bytearray], uvs) -> bool:
    """True if Forza's alpha test (texel alpha < 128 discarded) removes the
    whole UV triangle: fewer than ALPHA_KEEP_SHARE of the texels whose centres
    lie inside it pass. A triangle too small to hold a texel centre is judged
    by the texels under its corners and centroid. (Testing the bounding box, as
    triangle_max_alpha does, kept long thin decal triangles next to opaque
    artwork: the Raptor's hidden stripe came out as black patches.)"""
    import numpy as np

    width, height, rgba = atlas
    alpha = np.frombuffer(rgba, dtype=np.uint8)[3::4].reshape(height, width)
    xs = [u * width for u, _ in uvs]
    ys = [v * height for _, v in uvs]
    x0, x1 = max(0, int(math.floor(min(xs)))), min(width, int(math.ceil(max(xs))) + 1)
    y0, y1 = max(0, int(math.floor(min(ys)))), min(height, int(math.ceil(max(ys))) + 1)
    inside = None
    area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
    if x0 < x1 and y0 < y1 and abs(area) > 1e-12:
        gy, gx = np.mgrid[y0:y1, x0:x1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area
        mask = (w0 >= 0) & (w1 >= 0) & (w0 + w1 <= 1)
        if mask.any():
            inside = alpha[y0:y1, x0:x1][mask]
    if inside is None:
        points = list(zip(xs, ys)) + [(sum(xs) / 3, sum(ys) / 3)]
        inside = np.array([alpha[min(height - 1, max(0, int(y))), min(width - 1, max(0, int(x)))] for x, y in points])
    passed = int((inside >= 128).sum())
    return passed < max(1, ALPHA_KEEP_SHARE * len(inside))


def triangles_alpha_cut(atlas: tuple[int, int, bytearray], uvs) -> list[bool]:
    """triangle_alpha_cut of many UV triangles (uvs: (n, 3, 2)) at once: the texels inside
    each (trim_art.triangles_cells, the same texels and the same corner-and-centroid texels
    when it holds no centre) against Forza's alpha test. Triangles with a non-finite UV go
    through triangle_alpha_cut one by one (which raises, as it did)."""
    import numpy as np

    from dsfforza.convert import _geom

    width, height, rgba = atlas
    uv = np.asarray(uvs, dtype=np.float64).reshape(-1, 3, 2)
    if not np.isfinite(uv).all():
        return [triangle_alpha_cut(atlas, tri) for tri in uvs]
    alpha = np.frombuffer(rgba, dtype=np.uint8)[3::4].reshape(height, width)
    pts = uv * (width, height)
    ys, xs, offsets = _geom.triangles_cells((height, width), pts)
    running = np.zeros(len(ys) + 1, np.int64)
    np.cumsum(alpha[ys, xs] >= 128, out=running[1:])
    passed = running[offsets[1:]] - running[offsets[:-1]]  # texels passing the test, per triangle
    total = np.diff(offsets)
    return [int(p) < max(1, ALPHA_KEEP_SHARE * int(n)) for p, n in zip(passed.tolist(), total.tolist())]


def glass_name(name: str) -> str:
    """A Forza section name, lower case, with `lexan` read as `glass`. Forza's
    race cars name their polycarbonate glazing lexan<suffix> with the suffixes
    of glass<suffix> (master build of 2026-10-31: lexanF on 76 cars, lexanR 44,
    lexanLF/RF 69/70, lexanLR/RR 42/41, lexanLM/RM 13, lexanLHL/RHL 65,
    lexanLTL/RTL 39, lexanT 1), on glass materials."""
    n = name.lower()
    if n.startswith("glass"):
        return n.removesuffix("_fh4")  # one panel shared by a multi-piece FH4 window
    return "glass" + n[5:] if n.startswith("lexan") else n


def classify(name: str, *, factory_livery: bool = False) -> tuple[str, str | None]:
    """(role, texture family) for a technique name. Exact names first, then
    the prefix conventions of the technique list and CustomCarShaders.xml."""
    if factory_livery and name == "liveryBadge":
        return TEXTURED, NODAMAGE
    if name in TECHNIQUES:
        return TECHNIQUES[name]
    if name.startswith("dsf_") and any(s in name for s in (SCALE_SUFFIX, SOURCE_SUFFIX, GREY_SUFFIX)):  # trim_art's
        return classify(technique_scale(name)[0])
    n = name.lower()
    if n in BODY_WHEEL_BLUR_TECHNIQUES or n == "missing":
        return TRIM, None
    if n.startswith(("blur", "chrome_blur", "ghost")) or "shadow" in n:
        return SKIP, None
    if n.startswith("body") or n.endswith(("_paint", "paint")):
        return PAINT, NODAMAGE
    if n.startswith(("lights_gls", "detail_glass", "drl", "tail", "head", "indicator", "fog", "reverse")):
        return TEXTURED, LIGHTS
    if n.startswith("lights_"):
        return TRIM, LIGHTS
    if "window" in n or n.endswith("glass"):
        return GLASS, NODAMAGE
    if n.startswith(("rim", "tire", "wheel")) or n in ("tyre",):
        return TYRE, None
    if n.startswith(("cockpit_", "gauge")) or "badge" in n or "emblem" in n:
        return TEXTURED, NODAMAGE
    if n.startswith("chrome"):
        return CHROME, NODAMAGE
    return TRIM, NODAMAGE


# Confirmed-static (FH1 default.xex 0x82da03d0 at 0x82da069c..0x82da0a6c, FM4 default.xex
# 0x828f9c30 at 0x828f9e0c..0x828fa1c4): Forza's technique remapper tests a LOD-0 section's
# name with case-insensitive stristr (FH1 0x82c01680, FM4 0x82938238) against these 20
# substrings (structural cabin parts + the 15 carbin header gauge slots). Matched sections
# prepend "cockpit_" to their technique (sampling CockpitInteriorHiSampler = interior_LOD0);
# every other cockpit-carbin section (a_pillar, hood*, mirror*, glass*, lexan*, headlight*,
# taillight*, cagerace) keeps its exterior technique on nodamage_LOD0 / lights_LOD0
# (research/cockpit.md, "Cabin trims sample interior_LOD0").
COCKPIT_CABIN_SECTIONS: tuple[str, ...] = (
    "interior",
    "seat",
    "steering_wheel",
    "speed",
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
    "doorcard",  # "doorCard" in XEX (compared case-insensitively)
    "tach",
    "boot",
)


def is_cockpit_cabin(section: str) -> bool:
    """True when Forza's LOD-0 technique remapper (FH1 0x82da03d0, FM4 0x828f9c30) prepends
    `cockpit_` to `section`'s techniques (sampling interior_LOD0)."""
    low = section.lower()
    return any(key in low for key in COCKPIT_CABIN_SECTIONS)


def is_cockpit_exterior(section: str) -> bool:
    """True when a cockpit-carbin section keeps its exterior technique (nodamage_LOD0 /
    lights_LOD0) rather than remapping to `cockpit_<technique>`."""
    return not is_cockpit_cabin(section)


def classify_cockpit(name: str, section: str | None = None) -> tuple[str, str | None]:
    """classify() for <car>_cockpit.carbin subsections, following Forza's LOD-0
    technique remapper (FH1 0x82da03d0, FM4 0x828f9c30; research/cockpit.md,
    "Cabin trims sample interior_LOD0"):

    - cabin sections (`is_cockpit_cabin(section)`): Forza prepends `cockpit_`
      to their technique (plastic, leather, metal, bump_*, headliner, reflector,
      gauge*, badge...), binding CockpitInteriorHiSampler = interior_LOD0: dial
      faces, labels, and the cabin's leather, plastic and metal artwork and colour
      swatches. Their UV islands land on matching artwork there (M5 dial bezels
      and pedal, 370Z seat leather band, Range Rover clock face) and on unrelated
      nodamage_LOD0 content (white filler, a brake disc, the Mustang's red badge
      swatch);
    - exterior sections (`is_cockpit_exterior(section)`: A-pillars, bonnets,
      side mirrors, glass/lexan glazing, lamps, roll cage) keep their exterior
      techniques on nodamage_LOD0 / lights_LOD0;
    - gauge faces, needles and labels sample interior_LOD0 in any section;
      badges in the cabin too, but badges on exterior sections (the Firebird's
      bonnet decal, the M5 E28's mirror badge, the SVT Raptor's F-150 lettering,
      lexan window badges) land on their artwork in nodamage_LOD0 and on
      unrelated interior_LOD0 content, like the exterior's badges
      (research/cockpit.md, "Badges seen through the windscreen");
    - mirror glass (mirrorLeft/Middle/Right) is a render target in Forza:
      flat trim.
    Without `section` every non-gauge trim maps to nodamage_LOD0 (the old
    behaviour; callers that only need the role may omit it). Chrome counts as
    trim here: the interior entry draws it from the atlas like the other trims."""
    n = name.lower()
    if TECHNIQUES.get(name, (None,))[0] == SKIP:
        return SKIP, None
    if n == CABIN_BADGES:
        return TEXTURED, CABIN_BADGES
    outside = section is not None and is_cockpit_exterior(section)
    if n.startswith(("gauge", "z_gauge", "digital_gauge")) or ("badge" in n and not outside):
        return TEXTURED, INTERIOR
    if n.startswith("mirror"):
        return TRIM, None
    role, family = classify(name)
    if role == CHROME:
        role = TRIM
    if section is not None and not outside:
        if role in (TRIM, TEXTURED) and family is not None:
            return TEXTURED, INTERIOR
        return role, family
    if role == TRIM and family is not None:
        return TEXTURED, family
    return role, family


classify_cockpit.section_aware = True


def classify_wheel(name: str) -> tuple[str, str | None]:
    """classify() for the main carbin's `wheel` section (research/wheels.md):
    every rim technique (rim, chrome_rim, outer_rim, inner_rim, wheel_black,
    wheel_emblem...) samples the car's wheel texture, wheel.xds; the tyre takes
    DSF's shared tyre (forza2dsf.TyreMap unwraps it onto the vanilla tread and
    sidewall); Forza's spinning-blur discs, shadows and ghosts are left out
    (forza2dsf.wheel_blur_section's disc, WHEEL_BLUR_TECHNIQUE, samples the blur picture).
    Drawing the 40 testdrive cars' rim UV triangles over wheel.xds lands them on
    matching artwork (spoke shading, the Nissan, Audi, Bugatti and SVT caps,
    nuts); inner_rim is a swatch of it on some cars (250 GTO, S5S)."""
    n = name.lower()
    if n == WHEEL_BLUR_TECHNIQUE:
        return TEXTURED, WHEEL_BLUR  # forza2dsf.wheel_blur_section's disc
    if "blur" in n or "shadow" in n or n.startswith("ghost"):
        return SKIP, None
    if n.startswith(("tire", "tyre", "tread", "sidewall")):
        return TYRE, None
    return TEXTURED, WHEEL


# Rim shaders draw the wheel texture's colour times the technique's PaintScale
# (research/wheels.md, "Rim brightness"). Forza takes a wheel's shader settings from
# media/cars/Shared.zip ShaderSettings/Tire/Normal.xml (FH1 and FM4 alike) and the wheel
# archive's own ShaderSettings.xml (media/wheels/<car>, WHEEL_SETTINGS_FILE), never the car's
# ShaderSettings.xml or the shared Normal.xml (FH1 0x82543558, FM4 0x82407848; research/
# forza-lamps-blur-re.md section 2.5, #424). Races draw the `_V2` techniques (rim_V2,
# inner_rim_V2, blur_rim_V2...: the uploaded constants in FM4 and FH1 race frames, research/
# forza-recomp.md section 4), so a technique's values are Tire/Normal.xml's `<technique>_V2`
# section (its plain one where it has no `_V2`: outer_rim, rim_simple, rim_bump_metal), over
# which the archive's same section lies (wheel_shader_settings). The defaults below are those
# race sections of Tire/Normal.xml: rim 0.65 (Normal.xml has 0.75), inner_rim 0.4 (1.0),
# outer_rim 0, rim_simple and rim_bump_metal 0.5; wheel_emblem and chrome_rim have none.
WHEEL_PAINT_SCALE = {
    "rim": 0.65,
    "rim_v2": 0.65,
    "rim_simple": 0.5,
    "rim_bump_metal": 0.5,
    "inner_rim": 0.4,
    "inner_rim_v2": 0.4,
    "outer_rim": 0.0,
    "blur_rim": 0.65,
    "blur_rim_v2": 0.65,
    "blur_lip": 0.65,
    "blur_lip_v2": 0.65,
    "caliper": 1.0,
}
# The wheel techniques Tire/Normal.xml draws races with through their `_V2` section.
WHEEL_RACE_V2 = frozenset(
    {"rim", "inner_rim", "chrome_rim", "wheel_emblem", "blur_rim", "blur_lip", "chrome_blur_rim", "chrome_blur_lip"}
)
WHEEL_SETTINGS_FILE = "wheel_shadersettings.xml"  # port_car.extract_wheel's copy of the archive's ShaderSettings.xml


def wheel_shader_settings(car_dir: Path) -> dict[str, dict[str, float]]:
    """The wheel archive's own shader settings as a race draws them: per wheel technique
    (lower case, plain and `_v2` names alike) its `_v2` section where Tire/Normal.xml has one
    (WHEEL_RACE_V2), else the plain one; {} without the archive's file. The defaults
    (WHEEL_PAINT_SCALE, GLOSS_DEFAULTS, CHROME_GLOSS_DEFAULTS) are Tire/Normal.xml's race
    sections: pass this, not the car's shader_settings, for wheel techniques."""
    path = next((q for q in Path(car_dir).iterdir() if q.name.lower() == WHEEL_SETTINGS_FILE), None)
    if path is None:
        return {}
    own = parse_shader_settings(path.read_text(encoding="utf-8", errors="replace"))
    out = {}
    for name in {n[:-3] if n.endswith("_v2") else n for n in own}:
        race = f"{name}_v2" if name in WHEEL_RACE_V2 else name
        if race in own:
            out[name] = out[race] = own[race]
    return out


def _settings_text(car_dir: Path) -> str:
    path = next((p for p in Path(car_dir).iterdir() if p.name.lower() == "shadersettings.xml"), None)
    return path.read_text(encoding="utf-8", errors="replace") if path else ""


def shader_settings(car_dir: Path, *, colours=False) -> dict[str, dict[str, float]]:
    """The car's ShaderSettings.xml as {technique (lower case): {parameter: value}}
    (parse_shader_settings). {} without the file."""
    return parse_shader_settings(_settings_text(car_dir), colours=colours)


SCALAR_COLOURS = {"SpecularColor"}  # colour parameters parse_shader_settings keeps (RGB mean)
_SETTINGS_TOKEN = re.compile(r"<!--.*?-->|<\s*(/?)\s*([A-Za-z_][\w.]*)([^<>]*?)(/?)\s*>", re.S)
_SETTINGS_ATTR = re.compile(r'([A-Za-z_]\w*)\s*=\s*"([^"]*)"')


def _rgb_settings(out, technique, name, values):
    for channel in "rgb":
        try:
            value = float(values[channel])
        except (KeyError, ValueError):
            continue
        if math.isfinite(value):
            out.setdefault(technique, {})[name + "." + channel] = value


def _shader_parameters(text: str):
    """Yield technique, parameter and attributes, tolerating mismatched case and stray
    close tags in ShaderSettings.xml as Forza does. Preserve parameter spelling."""
    stack: list[str] = []
    for m in _SETTINGS_TOKEN.finditer(text):
        if m.group(0).startswith("<!--"):
            continue
        close, name, attrs, selfclose = m.groups()
        if close:
            if stack and stack[-1] == name.lower():
                stack.pop()
            continue
        values = dict(_SETTINGS_ATTR.findall(attrs))
        if selfclose or values:
            if len(stack) >= 2:
                yield stack[-1], name, values
        else:
            stack.append(name.lower())


def parse_shader_settings(text: str, *, colours=False) -> dict[str, dict[str, float]]:
    """A ShaderSettings XML (a car's, or the shared Normal.xml) as {technique (lower
    case): {parameter: value}}: scalar `value` parameters, and SpecularColor as the mean
    of its RGB (colours=True also keeps individual RGB components; chromatic SpecularColor
    entries also keep .r/.g/.b so gloss_params linearises each channel independently)."""
    out: dict[str, dict[str, float]] = {}
    for technique, name, values in _shader_parameters(text):
        if colours or (name == "TintColor" and technique.startswith("wheel_emblem")):
            _rgb_settings(out, technique, name, values)
        try:
            if name in SCALAR_COLOURS and all(c in values for c in "rgb"):
                rgb = tuple(float(values[c]) for c in "rgb")
                value = sum(rgb) / 3
                if not colours and all(math.isfinite(c) for c in rgb):
                    if len(set(rgb)) > 1:
                        _rgb_settings(out, technique, name, values)
                    elif technique in out:
                        for ch in "rgb":
                            out[technique].pop(f"{name}.{ch}", None)
            elif "value" in values:
                value = float(values["value"])
            else:
                continue
        except ValueError:
            continue
        if math.isfinite(value):
            out.setdefault(technique, {})[name] = value
    return out


def parse_lamp_settings(car_dir: Path) -> dict[str, dict[str, object]]:
    """Leniently parse all float and float4 params per technique from ShaderSettings.xml.

    Keys (both technique and parameter names) are stored lower-cased so typos like
    ``GlassCOlor`` (2 roster cars) resolve cleanly alongside standard spellings.
    """
    car_dir = Path(car_dir)
    if not car_dir.is_dir():
        return {}
    out: dict[str, dict[str, object]] = {}
    for technique, name, values in _shader_parameters(_settings_text(car_dir)):
        try:
            if "value" in values:
                val: object = float(values["value"])
            elif "r" in values:
                val = tuple(float(values.get(c, 0.0)) for c in "rgba")
            else:
                continue
        except ValueError:
            continue
        out.setdefault(technique, {})[name.lower()] = val
    return out


def wheel_paint_scale(technique: str, settings: dict[str, dict[str, float]]) -> float:
    """The PaintScale Forza applies to a wheel technique's texel colour: the wheel
    archive's race setting (wheel_shader_settings), else Tire/Normal.xml's
    (WHEEL_PAINT_SCALE), else 1 (the technique has none)."""
    chrome = chrome_diffuse_scale(settings, technique)
    if chrome is not None:  # chrome_rim: the texel times ChromeDiffuseScale under its reflection
        return chrome
    default = next((v for k, v in WHEEL_PAINT_SCALE.items() if k.lower() == technique.lower()), None)
    if default is None:
        return 1.0
    return settings.get(technique.lower(), {}).get("PaintScale", default)


# --- per-subsection resolution -------------------------------------------------

SWATCH_TEXELS = 4.0  # footprint below this many texels (both axes): one flat colour
TILING_LIMIT = 1.05  # UVs beyond [-0.05, 1.05]: a tiling texture, not the atlas
REFERENCE_SIZE = 1024  # atlas size used to measure footprints (nodamage.xds)


@dataclass
class SubMaterial:
    """What one subsection samples.

    role:       paint / glass / trim / tyre / textured / skip
    family:     nodamage / lights / interior (cockpit) / None (atlas baseSampler reads)
    kind:       "textured", "swatch", "tiling" or "none" (no UVs used)
    uv_transform: (x_off, x_scale, y_off, y_scale) for UV0
    bounds:     (u0, v0, u1, v1) of the transformed UVs over the triangles used
    colour:     RGBA averaged over the footprint (swatches; filled by
                `sample_colours`)
    """

    technique: str
    role: str
    family: str | None
    kind: str
    uv_transform: tuple[float, float, float, float]
    bounds: tuple[float, float, float, float]
    colour: tuple[int, int, int, int] | None = None

    def uv(self, raw: tuple[float, float]) -> tuple[float, float]:
        x_off, x_scale, y_off, y_scale = self.uv_transform
        return raw[0] * x_scale + x_off, raw[1] * y_scale + y_off

    def uv_array(self, raw):
        import numpy as np

        x_off, x_scale, y_off, y_scale = self.uv_transform
        arr = np.asarray(raw, dtype=np.float64)
        out = np.empty_like(arr)
        out[..., 0] = arr[..., 0] * x_scale + x_off
        out[..., 1] = arr[..., 1] * y_scale + y_off
        return out


def resolve(section: carbin.Section, sub: carbin.SubSection, classifier=classify) -> SubMaterial:
    if getattr(classifier, "section_aware", False):
        role, family = classifier(sub.material, section.name)
    else:
        role, family = classifier(sub.material)
    transform = tuple(sub.uv_transform[:4])
    pool = section.vertices_for(sub)
    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return SubMaterial(sub.material, role, family, "none", transform, (0, 0, 0, 0))
    x_off, x_scale, y_off, y_scale = transform
    uv0 = carbin.pool_arrays(pool)[2]
    used_uv = uv0[t_arr.ravel()]
    u_min_raw, v_min_raw = float(used_uv[:, 0].min()), float(used_uv[:, 1].min())
    u_max_raw, v_max_raw = float(used_uv[:, 0].max()), float(used_uv[:, 1].max())
    u0, u1 = u_min_raw * x_scale + x_off, u_max_raw * x_scale + x_off
    v0, v1 = v_min_raw * y_scale + y_off, v_max_raw * y_scale + y_off
    bounds = (u0 if u0 <= u1 else u1, v0 if v0 <= v1 else v1, u1 if u0 <= u1 else u0, v1 if v0 <= v1 else v0)
    colour = technique_colour(sub.material)
    if colour is not None:
        return SubMaterial(sub.material, role, family, "swatch", transform, bounds, colour=colour)
    if technique_scale(sub.material)[0] in (
        "dsf_trim_art",
        "dsf_trim_detail",
        "dsf_trim_art_lights",
        "dsf_trim_grey",
        "dsf_trim_gloss",
    ):
        # A split trim-art subset can be smaller than SWATCH_TEXELS (GTA body/frame,
        # GT3RSR bumperFa/matte_colors): pictures stay textured until Texturing.plan's
        # budget, and flat charts must reach _art_swatch's triangle sampler rather than
        # averaging unrelated texels in their UV bounding rectangle.
        kind = "textured"
    elif abs(x_scale) < 1e-5 and abs(y_scale) < 1e-5:
        kind = "swatch"  # every vertex samples one point
    elif min(bounds) < -(TILING_LIMIT - 1) or max(bounds) > TILING_LIMIT:
        kind = "tiling"
    elif (bounds[2] - bounds[0]) * REFERENCE_SIZE < SWATCH_TEXELS and (
        bounds[3] - bounds[1]
    ) * REFERENCE_SIZE < SWATCH_TEXELS:
        kind = "swatch"
    else:
        kind = "textured"
    return SubMaterial(sub.material, role, family, kind, transform, bounds)


def resolve_all(sections: list[carbin.Section], lod: int | None = None):
    """Yield (section, subsection, SubMaterial) for every subsection (at `lod`)."""
    for section in sections:
        classifier = classify_wheel if section.name.lower().startswith("wheel") else classify
        for sub in section.subsections:
            if lod is None or sub.lod == lod:
                yield section, sub, resolve(section, sub, classifier)


# Like scene_atlas, an offline Xbox conversion may supply sheets without
# replacing any files in its source folder. Keep concurrent builds isolated.
_BASE_TEXTURES = ContextVar("base_textures", default=None)
BASE_DIR = "base_textures"
_BASE_PAIR = ("nodamage.xds", "nodamage_lod0.xds")


@contextmanager
def base_textures(folder: Path, paths: dict[str, Path]):
    token = _BASE_TEXTURES.set((folder.resolve(), paths) if paths else None)
    try:
        yield
    finally:
        _BASE_TEXTURES.reset(token)


def selected_base(folder: Path, name: str) -> Path | None:
    current = _BASE_TEXTURES.get()
    return current[1].get(name) if current is not None and current[0] == folder.resolve() else None


def available_base_sheets(folder: Path) -> dict[str, Path] | None:
    """All readable nodamage*.xds sheets in `folder`, keyed by lower-case original filename.

    Checks loose root sheets, `base_textures/` originals extracted by Phase 1 (#1209),
    and the canonical pair mapped via `source.json` and any active `base_textures()` override.
    Returns None when `source.json` exists and is malformed (fail closed).
    """
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    files = {
        p.name.lower(): p
        for p in folder.iterdir()
        if p.name.lower().startswith("nodamage") and p.suffix.lower() == ".xds" and p.is_file()
    }
    sheets = {name: path for name, path in files.items() if name not in _BASE_PAIR}
    originals = folder / BASE_DIR
    if originals.is_dir():
        for p in originals.iterdir():
            low = p.name.lower()
            if low.startswith("nodamage") and p.suffix.lower() == ".xds" and p.is_file():
                sheets[low] = p
    bound: dict[str, str] = {}
    stamp_path = folder / "source.json"
    if stamp_path.is_file():
        try:
            stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(stamp, dict) or not isinstance(variants := stamp.get("variants", {}), dict):
            return None
        if any(not isinstance(v, str) for v in variants.values()):
            return None
        bound = {k.lower(): v.lower() for k, v in variants.items()}
    folder_resolved = folder.resolve()
    for key in _BASE_PAIR:
        selected = selected_base(folder, key)
        if selected is not None and selected.is_file():
            sel_name = selected.name.lower()
            if sel_name in _BASE_PAIR and selected.parent.resolve() == folder_resolved:
                sheets.setdefault(bound.get(sel_name, sel_name), selected)
            else:
                sheets[sel_name] = selected
        if key in files:
            sheets.setdefault(bound.get(key, key), files[key])
    return sheets


def resolve_base_paths(folder: Path, bases: Sequence[str], *, lod0: bool = False) -> list[Path]:
    """Resolve ordered `BaseTexture` stems/filenames to `.xds` paths in `folder`.

    Missing LOD0 variants (e.g. `TOY_RAV4Sport_04/nodamage_silvertrim_LOD0.xds`)
    fall back to plain `nodamage_lod0.xds`, then to `texture_path(..., NODAMAGE, lod0=lod0)`.
    """
    sheets = available_base_sheets(folder) or {}
    fallback = sheets.get("nodamage_lod0.xds" if lod0 else "nodamage.xds")
    if fallback is None:
        fallback = texture_path(folder, NODAMAGE, lod0=lod0)
    out: list[Path] = []
    for base in bases:
        stem = Path(base).stem.lower() or "nodamage"
        want = f"{stem}_lod0.xds" if lod0 else f"{stem}.xds"
        out.append(sheets.get(want, fallback))
    return out


def texture_path(car_dir: Path, family: str, lod0: bool = False, damaged: bool = False) -> Path:
    """The .xds file for a family in an extracted car folder (case-insensitive)."""
    main, high, damage = FAMILY_FILES[family]
    wanted = (damage if damaged else high if lod0 else main).lower()
    if family == NODAMAGE and not damaged and (selected := selected_base(car_dir, wanted)) is not None:
        return selected
    for path in car_dir.iterdir():
        if path.name.lower() == wanted:
            return path
    raise FileNotFoundError(f"{wanted} not in {car_dir}")


# --- the trim shaders' texel scale -------------------------------------------------
#
# Race shaders that blend body paint behind translucent texels. The shader's
# constant table decides this, not just Shared.zip/ShaderSettings/Normal.xml:
# it lists PaintColor for misc, plastic and matte whose pixel shaders never read it.
# See research/forza-materials.md, "Forza's trim shaders".
PAINT_TECHNIQUES = frozenset(
    [
        "badge2",
        "body",
        "body_2",
        "body_3",
        "body_sh",
        "body_simple",
        "body_traffic",
        "cage",
        "cloth",
        "cloth2",
        "cockpit_body",
        "debugbody",
        "debugbody_2",
        "debugspecular2",
        "dullplastic",
        "emblem",
        "engine",
        "engine_body",
        "engine_reflective",
        "headlight_paint",
        "lights_body",
        "mottled",
        "plastic_simple",
        "race_kit_red",
        "weatherstrip",
    ]
)
# Normal.xml's PaintScale for the trim-role techniques with no PaintColor.
TRIM_PAINT_SCALE = {"smooth_metal": 1.0, "rubber": 1.0, "scaling_text": 1.0}
# The trim techniques whose race pixel shader multiplies the base texel by PaintScale and
# has no PaintColor and no PristinePaintScale (confirmed-static: the technique table of
# media/shaders/cars/shaders_v16.fxobj, FH1 and FM4 alike, `tools/re/fxl.py techniques`; FH1
# misc runs 0x86914: `tfetch r6.xyz_, tf0` ... `mul r6.xyz_, r6.xyzz, c159{PaintScale}.x`;
# plastic2 0xb4b30, matte_colors 0xdf550, FM4's all on 0x1a7ec / 0x32f70; research/
# forza-materials.md, "Forza's trim shaders"), with Normal.xml's PaintScale (FH1 and FM4
# agree). A car's PristinePaintScale on them (the Volt's plastic2 0.6) is not read.
TEXEL_PAINT_SCALE = {
    "caliper": 1.0,
    "hub": 1.0,
    "misc": 0.25,
    "plastic": 0.75,
    "plastic2": 0.75,
    "embossed_plastic": 1.0,
    "embossed_plastic2": 1.0,
    "matte": 1.0,
    "matte_colors": 1.0,
    "matte_colors2": 1.0,
}
# dullplastic (0xb425c) scales only the paint behind the RGBA texel. The other
# three read tf0.w alone to mix paint and stripe, with no RGB texel to scale.
TEXEL_UNSCALED = frozenset({"dullplastic", "mottled", "cloth", "cloth2"})


def texel_scale(settings: dict[str, dict[str, float]], technique: str, *, fm4: bool = False) -> float:
    """The factor Forza's shader applies to this technique's opaque texels (linear
    light), from the car's ShaderSettings (shader_settings) over the shared defaults:
    PaintScale for the shaders that scale the texel by it (TEXEL_PAINT_SCALE,
    TRIM_PAINT_SCALE, wheel_paint_scale), 1 for the paint shaders without a texel scale
    (TEXEL_UNSCALED), PristinePaintScale for the others (the paint shaders with it:
    race_kit_red, engine, cage, weatherstrip; frame, defrost_lines); 1 when nothing applies.
    Unclamped above (shaders multiply directly; linear_to_srgb clamps output to [0, 1])."""
    n = technique.lower()
    params = settings.get(n, {})
    if n in TEXEL_UNSCALED:
        value = 1.0
    elif n == "rotor":
        # Normal.xml differs here (FH1 0xe10c8 and FM4 0x41178 both scale tf0.rgb).
        value = params.get("PaintScale", 1.0 if fm4 else 0.6)
    elif n in TEXEL_PAINT_SCALE:
        value = params.get("PaintScale", TEXEL_PAINT_SCALE[n])
    elif n in TRIM_PAINT_SCALE:
        value = params.get("PaintScale", TRIM_PAINT_SCALE[n])
    else:
        value = params.get("PristinePaintScale", 1.0)
    return max(0.0, value)


# --- the trim and rim shaders' specular and reflection -------------------------------
#
# Besides the texel, Forza's car shaders add a specular term, SpecularAmount x
# SpecularColor x the directional light x (R.L)^SpecularPower (R the view's reflection
# vector: Phong, not Blinn), and a cube-map reflection: CubeScale x FresnelScalar x a Fresnel term of
# FresnelIndex in the paint and trim shaders, CubeScale alone in the chrome ones
# (research/forza-materials.md, "Gloss: Forza's specular and reflection on trims and
# rims"). The defaults per technique are those of the shared
# media/cars/Shared.zip ShaderSettings/Normal.xml (FH1 and FM4 alike for these); a
# technique the file gives none of them to (black, wheel_black, grille1) has no
# specular and no reflection. A car's ShaderSettings.xml overrides them (the Cougar
# Eliminator's `misc`: SpecularAmount 0.5, SpecularPower 5, FresnelScalar 0.2).
# Per technique: SpecularAmount, SpecularPower, FresnelScalar, CubeScale, FresnelIndex.
GLOSS_DEFAULTS = {
    "misc": (0.2, 20.0, 0.1, 1.0, 1.65),
    "plastic": (1.0, 120.0, 0.0, 1.0, 1.65),
    "plastic2": (2.0, 8.0, 0.0, 1.0, 1.65),
    "plastic_simple": (1.0, 120.0, 0.0, 1.0, 1.65),
    "dullplastic": (0.3, 8.0, 0.0, 1.0, 1.65),
    "embossed_plastic": (4.0, 128.0, 0.0, 1.0, 1.65),
    "embossed_plastic2": (4.0, 128.0, 0.0, 1.0, 1.65),
    "matte": (1.5, 20.0, 0.0, 1.0, 1.65),
    "matte_colors": (0.75, 20.0, 0.0, 1.0, 1.65),
    "matte_colors2": (4.0, 128.0, 0.0, 1.0, 1.65),
    "rubber_trim": (1.0, 10.0, 0.0, 1.0, 1.65),
    "rubber_trim_2": (1.0, 10.0, 0.0, 1.0, 1.65),
    "weatherstrip": (0.3, 5.5, 0.0, 1.0, 1.65),
    "bumper_frame": (4.0, 128.0, 0.0, 1.0, 1.65),
    "bottom": (4.0, 128.0, 1.0, 1.0, 1.65),
    "bottom_2": (4.0, 128.0, 1.0, 1.0, 1.65),
    "frame": (0.0, 128.0, 0.0, 1.0, 1.65),
    "undercarriage": (0.0, 128.0, 0.0, 1.0, 1.65),
    "engine": (4.0, 128.0, 0.0, 1.0, 1.65),
    "cage": (4.0, 128.0, 1.0, 1.0, 1.65),
    "race_kit_red": (4.0, 128.0, 1.0, 1.0, 1.65),
    "defrost_lines": (4.0, 128.0, 0.0, 1.0, 1.65),
    "hub": (0.3, 25.0, 0.0, 1.0, 1.65),
    "rotor": (2.0, 10.0, 0.0, 1.0, 1.65),
    "caliper": (0.0, 128.0, 0.0, 1.0, 1.65),
    "badge": (4.0, 128.0, 1.0, 1.0, 1.65),
    "liverybadge": (0.0, 128.0, 0.3, 1.0, 1.55),  # FH1/FM4 Shared.zip Normal.xml
    "badge2": (4.0, 128.0, 1.0, 1.0, 1.65),
    "brake_badge": (4.0, 128.0, 0.0, 1.0, 1.65),
    "emblem": (0.0, 75.0, 1.0, 0.8, 1.65),
    # wheel techniques (classify_wheel): Tire/Normal.xml's race sections (WHEEL_RACE_V2), not
    # Normal.xml's; values it doesn't set (FresnelIndex on inner_rim, wheel_emblem and
    # outer_rim, FresnelScalar on wheel_emblem and rim_simple, CubeScale on rim_simple and
    # rim_bump_metal2) keep Normal.xml's
    "rim": (5.5, 6.5, 0.7, 0.2, 2.05),
    "rim_v2": (5.5, 6.5, 0.7, 0.2, 2.05),
    "rim_bump_metal": (4.0, 128.0, 1.0, 1.0, 1.65),
    "rim_bump_metal2": (4.0, 128.0, 1.0, 1.0, 1.65),
    "rim_simple": (4.0, 9.0, 0.0, 1.0, 1.65),
    "inner_rim": (0.0, 128.0, 0.0, 1.0, 1.65),
    "inner_rim_v2": (0.0, 128.0, 0.0, 1.0, 1.65),
    "outer_rim": (0.0, 128.0, 0.0, 1.0, 1.65),
    "wheel_emblem": (4.0, 128.0, 1.0, 1.0, 1.65),
    "wheel_emblem_v2": (4.0, 128.0, 1.0, 1.0, 1.65),
}
# Chrome shaders: no specular, the cube map times CubeScale at every angle, the texel
# times ChromeDiffuseScale. technique: (CubeScale, ChromeDiffuseScale): Tire/Normal.xml's
# chrome_rim_V2 (Normal.xml's chrome_rim has 1.0 and 0.5).
CHROME_GLOSS_DEFAULTS = {
    "chrome_rim": (0.75, 0.1),
    "chrome_rim_v2": (0.75, 0.1),
}
# SpecularColor (sRGB, linearised per channel in gloss_params) of the techniques
# Normal.xml / Tire/Normal.xml don't give white (1, 1, 1); Forza's float4 upload
# routine (FH1 0x82c44740 -> 0x8244d220, FM4 0x8285cfd0 -> 0x82346b90) applies IEC
# sRGB-to-linear per channel before the pixel shader multiplies SpecularAmount by it.
SPECULAR_COLOUR_DEFAULTS: dict[str, float | tuple[float, float, float]] = {
    "plastic": 0.4,
    "plastic2": 0.4,
    "plastic_simple": 0.4,
    "matte": 0.3,
    "matte_colors": 0.3,
    "rubber_trim": 0.5,
    "rubber_trim_2": 0.5,
    "frame": 0.04,
    "rotor": (1.0, 0.95, 0.8),
    "rim": 1.0,  # Tire/Normal.xml's rim_V2 (Normal.xml's rim: 0)
    "inner_rim": 0.78,
    "inner_rim_v2": 0.78,
    "outer_rim": 0.78,
}
# Rec. 709 linear-light luminance weights (matching wheels._ROTOR_LUMA, dsf_materials._LUMA, paint.REC709).
_REC709_LUMA = (0.2126, 0.7152, 0.0722)


def _srgb_scalar_to_linear(c: float) -> float:
    """CPU sRGB-to-linear transfer Forza applies to float4 ShaderSettings RGB before upload
    (FH1 0x82c44740 -> 0x8244d220, FM4 0x8285cfd0 -> 0x82346b90; unclamped above 1)."""
    c = float(c)
    if not math.isfinite(c) or c <= 0.0:
        return 0.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _specular_colour_linear(own: dict[str, float], technique: str) -> float:
    """Linear Rec. 709 luminance of Forza's sRGB SpecularColor (per-channel upload)."""
    if all(f"SpecularColor.{ch}" in own for ch in "rgb"):
        return sum(w * _srgb_scalar_to_linear(own[f"SpecularColor.{ch}"]) for w, ch in zip(_REC709_LUMA, "rgb"))
    colour = own.get("SpecularColor")
    if colour is None or (isinstance(colour, (tuple, list)) and len(colour) == 0):
        colour = SPECULAR_COLOUR_DEFAULTS.get(technique, 1.0)
    if isinstance(colour, (tuple, list)):
        if len(colour) == 3:
            return sum(w * _srgb_scalar_to_linear(ch) for w, ch in zip(_REC709_LUMA, colour))
        return sum(_srgb_scalar_to_linear(ch) for ch in colour) / len(colour)
    return _srgb_scalar_to_linear(colour)


@dataclass(frozen=True)
class Gloss:
    """A technique's specular and reflection (GLOSS_DEFAULTS, a car's ShaderSettings).
    fresnel_scalar None: a chrome shader (reflection at every angle, no Fresnel term)."""

    specular: float
    power: float
    fresnel_scalar: float | None
    cube: float
    fresnel_index: float = 1.65

    @property
    def f0(self) -> float:
        """Reflectance at normal incidence of the Fresnel term (Schlick, FresnelIndex)."""
        n = self.fresnel_index
        return ((n - 1) / (n + 1)) ** 2

    @property
    def reflection(self) -> float:
        """Strength of the reflection at grazing angles (CubeScale x FresnelScalar)."""
        return self.cube * (1.0 if self.fresnel_scalar is None else self.fresnel_scalar)


def gloss_params(settings: dict[str, dict[str, float]], technique: str) -> Gloss | None:
    """The Forza specular and reflection of a technique (its source technique for
    trim_art's subsections, technique_source), the car's ShaderSettings (shader_settings)
    over GLOSS_DEFAULTS and SPECULAR_COLOUR_DEFAULTS (the specular is SpecularAmount x
    linear(SpecularColor), matching FH1 0x82c44740 / FM4 0x8285cfd0); None for a technique
    without either (black, wheel_black, the cockpit and lamp techniques: not handled here)."""
    n = technique_source(technique).lower()
    own = settings.get(n, {})
    if n in CHROME_GLOSS_DEFAULTS:
        cube, _ = CHROME_GLOSS_DEFAULTS[n]
        return Gloss(0.0, 1.0, None, max(0.0, own.get("CubeScale", cube)))
    if n not in GLOSS_DEFAULTS:
        return None
    spec, power, scalar, cube, index = GLOSS_DEFAULTS[n]
    colour = _specular_colour_linear(own, n)
    return Gloss(
        max(0.0, own.get("SpecularAmount", spec) * colour),
        max(0.0, own.get("SpecularPower", power)),
        max(0.0, own.get("FresnelScalar", scalar)),
        max(0.0, own.get("CubeScale", cube)),
        max(1.0, own.get("FresnelIndex", index)),
    )


def chrome_diffuse_scale(settings: dict[str, dict[str, float]], technique: str) -> float | None:
    """ChromeDiffuseScale of a chrome wheel technique (the texel's share of its colour),
    None for the others."""
    n = technique.lower()
    if n not in CHROME_GLOSS_DEFAULTS:
        return None
    return max(0.0, settings.get(n, {}).get("ChromeDiffuseScale", CHROME_GLOSS_DEFAULTS[n][1]))


def srgb_to_linear(c):
    """sRGB 0..1 -> linear (numpy arrays or floats)."""
    import numpy as np

    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    import numpy as np

    c = np.clip(np.asarray(c, dtype=np.float64), 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def scale_texels(rgb, scale: float):
    """8-bit sRGB values (any shape, numpy) multiplied by `scale` in linear light."""
    import numpy as np

    if scale == 1.0:
        return np.asarray(rgb)
    return np.rint(linear_to_srgb(srgb_to_linear(np.asarray(rgb) / 255.0) * scale) * 255).astype(np.int64)


# A family's atlas with its RGB scaled (texel_scale): "<family>*<scale>". Texturing gives
# trims whose technique scales its texels their own regions in it (trim_art).
SCALED_SEP = "*"
# Distinct keys in a cockpit that also draws main-carbin panels. Their UVs
# index nodamage.xds / Lights.xds, not the cockpit's *_LOD0.xds sheets.
COCKPIT_MAIN = {NODAMAGE: f"{NODAMAGE}{SCALED_SEP}main", LIGHTS: LIGHTS_RAW}


def scaled_family(family: str, scale: float) -> str:
    return family if scale == 1.0 else f"{family}{SCALED_SEP}{scale_key(scale)}"


def base_family(family: str | None) -> str | None:
    if not family:
        return family
    if family in (LIGHTS_RAW, LIGHTS_FH4):
        return LIGHTS
    return family.split(SCALED_SEP, 1)[0]


def family_scale(family: str) -> float:
    return float(family.split(SCALED_SEP, 1)[1]) if SCALED_SEP in family else 1.0


@dataclass(frozen=True)
class SceneSheets:
    """FH4 uses the top of Lights for lamp cells where the cabin stores gauge art."""

    rgba: bytes
    lights: bytes
    # Cell bounds in normalized sheet coordinates and the source IsMetal/gloss.
    backings: tuple[tuple[float, float, float, float, tuple[bool, float]], ...]

    cabin_badges: tuple[int, int, bytes] | None = field(default=None, kw_only=True)
    # Cell bounds in normalized sheet coordinates and unit linear emission chromaticity (r, g, b).
    emissions: tuple[tuple[float, float, float, float, tuple[float, float, float]], ...] = field(
        default=(), kw_only=True
    )

    def backing(self, bounds):
        u, v, right, bottom = bounds
        return next(
            (spec for x, y, r, b, spec in self.backings if x <= u <= right <= r and y <= v <= bottom <= b), None
        )

    def emission(self, bounds):
        u, v, right, bottom = bounds
        return next((rgb for x, y, r, b, rgb in self.emissions if x <= u <= right <= r and y <= v <= bottom <= b), None)


# Different parts of the converter open independent caches for the same source.
# Scope the decoded atlas to this build and its folder, including nested builds.
_SCENE_ATLAS = ContextVar("scene_atlas", default=None)


@contextmanager
def scene_atlas(folder: Path, width: int, height: int, rgba: bytes | SceneSheets):
    sheets = rgba if isinstance(rgba, SceneSheets) else None
    if sheets is not None:
        rgba = sheets.rgba
        if len(sheets.lights) != len(rgba):
            raise ValueError("Inconsistent FH4 lights atlas")
    if width <= 0 or height <= 0 or len(rgba) != width * height * 4:
        raise ValueError("Invalid scene atlas")
    token = _SCENE_ATLAS.set((folder.resolve(), (width, height, rgba), sheets))
    try:
        yield
    finally:
        _SCENE_ATLAS.reset(token)


def decoded_atlas(folder: Path):
    current = _SCENE_ATLAS.get()
    return current[1] if current is not None and current[0] == folder.resolve() else None


def scene_sheets(folder: Path) -> SceneSheets | None:
    current = _SCENE_ATLAS.get()
    return current[2] if current is not None and current[0] == folder.resolve() else None


class AtlasCache:
    """Decoded Forza atlases (RGBA, top mip) for one car folder. Each cache has
    its own copy of the texels (callers change them: fill_transparent), unless
    `read_only=True` (returns the shared immutable bytes directly); the
    decoding is shared by every cache of the process (_decoded). A scaled family
    (scaled_family) is its base family's atlas with the RGB scaled (alpha kept).
    LIGHTS_RAW reads the untouched decoded Lights atlas independently of any
    in-place edits made to LIGHTS."""

    def __init__(self, car_dir: Path, lod0: bool = False, *, read_only: bool = False):
        self.car_dir, self.lod0, self.read_only, self._cache = car_dir, lod0, read_only, {}

    def get(self, family: str) -> tuple[int, int, bytearray | bytes]:
        if family == LIGHTS_FH4:
            return self.get(LIGHTS_RAW)
        if family not in self._cache:
            if (atlas := decoded_atlas(self.car_dir)) is not None and (
                family == LIGHTS_RAW or base_family(family) == family
            ):
                width, height, rgba = atlas
                if sheets := scene_sheets(self.car_dir):
                    if family in (LIGHTS, LIGHTS_RAW):
                        rgba = sheets.lights
                    elif family == CABIN_BADGES and sheets.cabin_badges is not None:
                        width, height, rgba = sheets.cabin_badges
                self._cache[family] = (width, height, rgba if self.read_only else bytearray(rgba))
            elif family == LIGHTS_RAW:
                width, height, rgba = _decoded(texture_path(self.car_dir, LIGHTS, self.lod0))
                self._cache[family] = (width, height, rgba if self.read_only else bytearray(rgba))
            else:
                base = base_family(family)
                if base != family:
                    try:
                        base_path = texture_path(self.car_dir, base, self.lod0)
                    except FileNotFoundError:
                        base_path = None
                    use_cached = base_path is not None and (base not in self._cache or self.read_only)
                    if base_path is not None and not use_cached:
                        _, _, raw_base = _decoded(base_path)
                        use_cached = memoryview(self._cache[base][2]) == memoryview(raw_base)
                    if use_cached and base_path is not None:
                        width, height, rgba = _decoded_scaled(base_path, family_scale(family))
                        self._cache[family] = (width, height, rgba if self.read_only else bytearray(rgba))
                    else:
                        import numpy as np

                        width, height, rgba = self.get(base)
                        lut = scale_texels(np.arange(256), family_scale(family)).astype(np.uint8)
                        out = bytearray(bytes(rgba).translate(lut.tobytes()))
                        np.frombuffer(out, dtype=np.uint8)[3::4] = np.frombuffer(rgba, dtype=np.uint8)[3::4]
                        self._cache[family] = (width, height, out)
                else:
                    width, height, rgba = _decoded(texture_path(self.car_dir, family, self.lod0))
                    self._cache[family] = (width, height, rgba if self.read_only else bytearray(rgba))
        return self._cache[family]


_DECODED: dict = {}  # (path, size, mtime[, scale]) -> (width, height, RGBA bytes), most recent last
DECODED_KEEP = 16  # textures kept decoded (a car's exterior, wheel, scaled and cockpit atlases)


def _decoded(path: Path) -> tuple[int, int, bytes]:
    """xds.untile + xds.decode_rgba of a texture file, decoded once per process
    while the file is unchanged (the cockpit and the exterior read some atlases
    two or three times)."""
    from dsfforza.formats import xds

    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    if key in _DECODED:
        _DECODED[key] = _DECODED.pop(key)
    else:
        blocks, width, height, fourcc = xds.untile(path.read_bytes())
        _DECODED[key] = (width, height, bytes(xds.decode_rgba(blocks, width, height, fourcc)))
        while len(_DECODED) > DECODED_KEEP:
            del _DECODED[next(iter(_DECODED))]
    return _DECODED[key]


def _decoded_scaled(path: Path, scale: float) -> tuple[int, int, bytes]:
    """Cached RGB-scaled RGBA bytes of `path` inside `_DECODED` (keyed by path, stat, scale)."""
    import numpy as np

    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns, scale_key(scale))
    if key in _DECODED:
        _DECODED[key] = _DECODED.pop(key)
        return _DECODED[key]
    width, height, rgba = _decoded(path)
    lut = scale_texels(np.arange(256), scale).astype(np.uint8)
    out = bytearray(rgba.translate(lut.tobytes()))
    np.frombuffer(out, dtype=np.uint8)[3::4] = np.frombuffer(rgba, dtype=np.uint8)[3::4]
    val = (width, height, bytes(out))
    _DECODED[key] = val
    while len(_DECODED) > DECODED_KEEP:
        del _DECODED[next(iter(_DECODED))]
    return val


def footprint_colour(atlas: tuple[int, int, bytearray], bounds) -> tuple[int, int, int, int]:
    """Average RGBA of the atlas texels under a UV rectangle (at least one texel)."""
    width, height, rgba = atlas
    x0 = max(0, min(width - 1, int(bounds[0] * width)))
    y0 = max(0, min(height - 1, int(bounds[1] * height)))
    x1 = max(x0 + 1, min(width, int(bounds[2] * width + 0.999)))
    y1 = max(y0 + 1, min(height, int(bounds[3] * height + 0.999)))
    total, count = [0, 0, 0, 0], 0
    for y in range(y0, y1):
        row = rgba[(y * width + x0) * 4 : (y * width + x1) * 4]
        for c in range(4):
            total[c] += sum(row[c::4])
        count += x1 - x0
    return tuple(t // count for t in total)


def fill_transparent(atlas: tuple[int, int, bytearray], rgb, below: int = 16) -> int:
    """Overwrite, in place, the RGB of texels whose alpha is under `below`
    (alpha kept). Returns how many texels changed."""
    import numpy as np

    _, _, rgba = atlas
    px = np.frombuffer(rgba, dtype=np.uint8).reshape(-1, 4)
    mask = px[:, 3] < below
    px[mask, :3] = np.asarray(rgb[:3], dtype=np.uint8)
    return int(mask.sum())


def sample_colours(materials: list[SubMaterial], atlases: AtlasCache) -> None:
    """Fill `colour` for swatch subsections from their family's atlas."""
    for m in materials:
        if m.kind == "swatch" and m.family:
            m.colour = footprint_colour(atlases.get(m.family), m.bounds)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("car", type=Path, help="extracted car folder")
    parser.add_argument("--carbin", help="carbin file name (default <folder name>.carbin)")
    parser.add_argument("--lod", type=int, default=1)
    parser.add_argument("--colours", action="store_true", help="sample swatch colours (decodes the atlases)")
    args = parser.parse_args(argv)

    name = args.carbin or f"{args.car.name}.carbin"
    sections = carbin.parse((args.car / name).read_bytes())
    rows = [m for _, _, m in resolve_all(sections, args.lod)]
    if args.colours:
        sample_colours(rows, AtlasCache(args.car, lod0="lod0" in name.lower() or "cockpit" in name.lower()))
    by_name: dict[str, list[SubMaterial]] = {}
    for m in rows:
        by_name.setdefault(m.technique, []).append(m)
    print(f"{'technique':22} {'role':9} {'atlas':9} subs  kinds                      uv bounds")
    for technique in sorted(by_name):
        ms = by_name[technique]
        kinds = {}
        for m in ms:
            kinds[m.kind] = kinds.get(m.kind, 0) + 1
        b = [
            min(m.bounds[0] for m in ms),
            min(m.bounds[1] for m in ms),
            max(m.bounds[2] for m in ms),
            max(m.bounds[3] for m in ms),
        ]
        colours = sorted({m.colour for m in ms if m.colour})
        kind_text = " ".join(f"{k}:{v}" for k, v in sorted(kinds.items()))
        extra = f"  swatch {colours[:3]}" if colours else ""
        print(
            f"{technique:22} {ms[0].role:9} {ms[0].family or '-':9} {len(ms):4}  {kind_text:26} "
            f"[{b[0]:.3f},{b[1]:.3f}]-[{b[2]:.3f},{b[3]:.3f}]{extra}"
        )


if __name__ == "__main__":
    sys.exit(main())
