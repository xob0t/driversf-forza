"""HUD badges, maker list logos and paint shading of the garage pictures
(research/gui-assets.md: "Unlimited badges and plates", "Maker list logos",
"Tone")."""

from __future__ import annotations

import re

import numpy as np

from dsfforza import REPO
from dsfforza.game import car_render as cr
from dsfforza.game import gui_assets as g

MOD_HUD = (REPO / "tools" / "asi" / "src" / "mod_hud.cpp").read_text(encoding="utf-8")


def _cars(*specs):
    cars = [{"media": media} for media, _make, _model in specs]
    texts = {media: {"make": make, "model": model, "family": None} for media, make, model in specs}
    return cars, texts


def test_slot_codes_are_the_plugins_and_draw_as_glyphs():
    codes = re.search(r"kSlotCodes\[\] = \{([^}]*)\}", MOD_HUD).group(1)
    assert tuple(int(c) for c in codes.split(",")) == g.HUD_SLOT_CODES
    # The narrow text layout (FUN_00726320) tabs at 9 and breaks the line at 10..13.
    assert not set(g.HUD_SLOT_CODES) & {0, 9, 10, 11, 12, 13}
    assert all(c < 0x20 for c in g.HUD_SLOT_CODES)


def test_glyph_strings_match_the_plugin():
    base = int(re.search(r"kGlyphStringBase = (\d+);", MOD_HUD).group(1))
    assert base == g.GLYPH_STRING_BASE
    assert g.glyph_strings([0x100, 0x2FB]) == {base + 0x100: "Ā", base + 0x2FB: "˻"}
    # Not in the range of the vanilla strings or of the new name strings.
    assert g.GLYPH_STRING_BASE > g.FIRST_STRING_ID + 50000


def test_maker_without_a_logo_gets_a_text_badge():
    cars, texts = _cars(("BUS_TOUR_12", "Bus", "Tour Bus"), ("ZZZ_A_01", "Zed", "A"), ("ZZZ_B_01", "Zed", "B"))
    logo = g.Image(40, 40, fill=(200, 0, 0, 255))

    def logos(make):
        return logo if make.upper() == "ZED" else None

    entries, glyphs, notes = g.plan_wide_glyphs(cars, texts, {}, {}, logos)
    assert notes["no_logo"] == ["BUS"]
    bus = entries["BUS_TOUR_12"]["ManufacturerGlyph"]
    zed = entries["ZZZ_A_01"]["ManufacturerGlyph"]
    assert entries["ZZZ_B_01"]["ManufacturerGlyph"] == zed != bus
    assert glyphs[bus].kind == "badge" and glyphs[bus].w > g.TEXT_BADGE_H >= glyphs[bus].h
    assert (glyphs[zed].w, glyphs[zed].h) == (g.BADGE_BOX[1], g.BADGE_BOX[1])  # a square logo: the box's height

    # The one-byte plan too: no car keeps the host's badge.
    one, _, notes1 = g.plan_glyphs(cars, texts, {}, {}, [212, 213, 245, 252, 244], logos)
    assert notes1["no_logo"] == ["BUS"]
    assert all("Manufacturer" in e for e in one.values())


def test_every_car_gets_a_badge_and_plate_code_even_without_free_codes():
    """A car without Manufacturer/Model in hud.lua would get register.lua's fallback;
    with no code left for a blank glyph, the blank is BLANK_CODE (" " draws nothing)."""
    cars, texts = _cars(("ZZZ_A_01", "Zed", "A"), ("YYY_B_01", "Why", "B"))
    for free in ([], [212]):
        entries, glyphs, notes = g.plan_glyphs(cars, texts, {}, {}, list(free), lambda _make: None)
        for e in entries.values():
            assert "Manufacturer" in e and "Model" in e, (free, e)
        assert {notes["blank_badge_code"], notes["blank_plate_code"]} == {g.BLANK_CODE, *free}
        assert g.BLANK_CODE not in glyphs
    assert g.BLANK_CODE == 32 and g.BLANK_CODE not in g.FREE_CODES + g.SPARE_CODES + g.UNTESTED_CODES
    lua = (REPO / "tools" / "game" / "lua" / "dsfcars" / "register.lua").read_text(encoding="utf-8")
    assert int(re.search(r"local BLANK_GLYPH = (\d+)", lua).group(1)) == g.BLANK_CODE


def test_paint_mixes_by_view_angle():
    p = cr.Paint((0.08, 0.0, 0.0), (0.2, 0.02, 0.05), power=10.0, bias=0.01)
    facing, grazing = p.at(np.array([1.0, 0.0]))
    assert np.allclose(facing, np.array(p.c2) + 0.01 * (np.array(p.c3) - np.array(p.c2)))
    assert np.allclose(grazing, p.c3)
    flat = cr.Paint.flat((128, 128, 128))
    assert np.allclose(flat.at(np.array([0.3, 0.9])), flat.c2)


def test_forza_ui_without_the_fh1_disc():
    """A build from FM4 discs only (install.ps1 -Iso <FM4 disc>): the GUI step looked for
    assets/Forza.Horizon.XBOX360.iso by name and failed, so the cars got no hud.lua and
    showed another car's nameplate (issue #98). Without the discs: no logos, text badges."""
    ui = g.ForzaUI.of([])
    assert ui.logo("Ford") is None and ui.thumbnail(1) is None
    assert g.forza_emblem_logo(ui).w > 0  # a text badge
    ui.close()
    ui = g.ForzaUI(None, REPO / "no such.iso")
    assert ui.logo("Renault") is None
    ui.close()


def test_stock_nameplate_normalized_fallback():
    """Exact (dsf_make, model) matches first; otherwise an unambiguous same-maker fallback
    ignoring spacing, punctuation and combining accents reuses the stock plate in both
    plan_glyphs and plan_wide_glyphs without matching across makers (issue #106)."""
    makes = {
        "LAMBORGHINI": (49, "ID:242764"),
        "RUF": (59, "ID:242774"),
        "CHEVROLET": (39, "ID:242754"),
        "AUDI": (36, "ID:242751"),
        "NISSAN": (54, "ID:242768"),
    }
    models = {
        ("LAMBORGHINI", "MURCIÉLAGO LP640"): (209, "ID:242879"),
        ("LAMBORGHINI", "MURCIÉLAGO LP670-4 SV"): (207, "ID:242880"),
        ("RUF", "CTR YELLOW BIRD"): (237, "ID:242891"),
        ("CHEVROLET", "CORVETTE"): (112, "ID:242845"),
        ("CHEVROLET", "CORVETTE ZR1"): (114, "ID:242847"),
        ("AUDI", "TT RS COUPÉ"): (94, "ID:242801"),
        ("NISSAN", "GT-R"): (221, "ID:242887"),
    }
    cars, texts = _cars(
        ("LAM_MurcielagoLP640_07", "LAMBORGHINI", "MURCIÉLAGO LP640"),
        ("LAM_LP6704SV_10", "LAMBORGHINI", "MURCIÉLAGO LP 670-4 SV"),
        ("RUF_Yellowbird_87", "RUF", "CTR YELLOWBIRD"),
        ("CHE_CorvetteZR1_70", "CHEVROLET", "CORVETTE ZR-1"),
        ("AUD_TTRS_10", "AUDI", "TT RS COUPE"),
        ("ULT_GTR_12", "ULTIMA", "GTR"),
    )
    texts["CHE_CorvetteZR1_70"]["family"] = "CORVETTE"
    texts["AUD_TTRS_10"]["family"] = "TT"

    one, _, notes1 = g.plan_glyphs(cars, texts, makes, models, [212, 213, 245, 252], lambda _make: None)
    assert (one["LAM_MurcielagoLP640_07"]["Model"], one["LAM_MurcielagoLP640_07"]["ModelName"]) == (209, "ID:242879")
    assert (one["LAM_LP6704SV_10"]["Model"], one["LAM_LP6704SV_10"]["ModelName"]) == (207, "ID:242880")
    assert (one["RUF_Yellowbird_87"]["Model"], one["RUF_Yellowbird_87"]["ModelName"]) == (237, "ID:242891")
    # Normalized model match wins over exact family ("CORVETTE" -> 112).
    assert (one["CHE_CorvetteZR1_70"]["Model"], one["CHE_CorvetteZR1_70"]["ModelName"]) == (114, "ID:242847")
    assert (one["AUD_TTRS_10"]["Model"], one["AUD_TTRS_10"]["ModelName"]) == (94, "ID:242801")
    # Ultima "GTR" must not reuse Nissan's "GT-R" (221).
    assert one["ULT_GTR_12"]["Model"] != 221
    assert one["ULT_GTR_12"]["ModelName"] == "GTR"
    assert list(notes1["plates"]) == ["GTR"]

    wide, _, notes_w = g.plan_wide_glyphs(cars, texts, makes, models, lambda _make: None)
    for media in (
        "LAM_MurcielagoLP640_07",
        "LAM_LP6704SV_10",
        "RUF_Yellowbird_87",
        "CHE_CorvetteZR1_70",
        "AUD_TTRS_10",
    ):
        assert "ModelGlyph" not in wide[media], media
    assert "ModelGlyph" in wide["ULT_GTR_12"]
    assert list(notes_w["plates"]) == ["GTR"]


def test_stock_model_collision_and_empty_norm():
    """Two distinct stock entries collapsing to one normalized key stay available for exact
    matches only; an ambiguous fallback returns None regardless of dict order, and
    punctuation-only names never match on an empty normalized key."""
    ambiguous = {
        ("MAKE", "FOO-BAR"): (10, "ID:1"),
        ("MAKE", "FOO BAR"): (11, "ID:2"),
        ("MAKE", "---"): (12, "ID:3"),
    }
    rev = dict(reversed(list(ambiguous.items())))
    for table in (ambiguous, rev):
        norm = g.normalized_models(table)
        assert g.stock_model(table, "MAKE", "FOO-BAR", norm) == (10, "ID:1")
        assert g.stock_model(table, "MAKE", "FOO BAR", norm) == (11, "ID:2")
        assert g.stock_model(table, "MAKE", "FOOBAR", norm) is None
        assert g.stock_model(table, "MAKE", "   ", norm) is None
    # Two keys pointing at the same stock entry are not a collision.
    same = {("MAKE", "FOO-BAR"): (10, "ID:1"), ("MAKE", "FOO BAR"): (10, "ID:1")}
    assert g.stock_model(same, "MAKE", "FOOBAR") == (10, "ID:1")
