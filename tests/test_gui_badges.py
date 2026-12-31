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
    showed another car's nameplate (issue #98). Without discs or cached logos: no logos, text badges."""
    from unittest import mock

    missing = REPO / "out" / "db" / "__missing_xbox_logos__.zip"
    with mock.patch.object(g.sources, "xbox_logos_cache_path", return_value=missing):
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


# --- Forza model-script emblem nameplates (issue #139) ----------------------------------


def _word_rgba(text: str, *, color=(220, 220, 220)) -> np.ndarray:
    """Crisp RGBA cutout of `text` using the core stroke mask (for offline unit tests)."""
    mask = g._clean_word_mask(text, 0.0)
    assert mask is not None
    arr = np.zeros((*mask.shape, 4), dtype=np.uint8)
    on = mask > 0.5
    arr[on, 0], arr[on, 1], arr[on, 2], arr[on, 3] = (*color, 255)
    return arr


def _make_cluster(
    rgba: np.ndarray,
    zone: str,
    *,
    w_cm: float = 14.0,
    h_cm: float = 3.0,
    pos: tuple[float, float, float] = (0.3, 0.7, 2.0),
) -> dict:
    return {
        "img": rgba,
        "raw": rgba,
        "zone": zone,
        "w_cm": w_cm,
        "h_cm": h_cm,
        "aspect": w_cm / h_cm,
        "pos": pos,
        "nrm": (0.0, 0.0, 1.0) if zone.startswith("rear") else (1.0, 0.0, 0.0),
    }


def test_emblem_nameplate_falls_back_gracefully_without_assets():
    """Offline/Web Builder builds without cached carbin or nodamage.xds return None cleanly."""
    import tempfile
    from pathlib import Path

    assert g.emblem_nameplate(None, "NIS_370Z_10", "Nissan", "370Z") is None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        assert g.emblem_nameplate(root / "missing", "NIS_370Z_10", "Nissan", "370Z") is None
        empty = root / "NIS_370Z_10"
        empty.mkdir()
        assert g.emblem_nameplate(empty, "NIS_370Z_10", "Nissan", "370Z") is None
        (empty / "NIS_370Z_10.carbin").write_bytes(b"not a carbin")
        (empty / "nodamage.xds").write_bytes(b"not an xds")
        assert g.emblem_nameplate(empty, "NIS_370Z_10", "Nissan", "370Z") is None


def test_emblem_plates_preserve_vanilla_stock_and_dedupe_wide_glyphs():
    """Cars matching a vanilla stock plate keep it; non-vanilla cars use their Forza emblem
    plate in plan_glyphs and plan_wide_glyphs, with distinct generations keeping separate
    wide glyph codes while identical emblem plates share one."""
    makes = {"BMW": (38, "ID:1"), "NISSAN": (54, "ID:2")}
    models = {("NISSAN", "370Z"): (220, "ID:10")}
    cars, texts = _cars(
        ("NIS_370Z_10", "NISSAN", "370Z"),
        ("BMW_E36M3_97", "BMW", "M3"),
        ("BMW_M3_08", "BMW", "M3"),
        ("BMW_M3Copy_08", "BMW", "M3"),
        ("BMW_NoEmblem_99", "BMW", "UNKNOWN"),
    )
    emb_e36 = g.Image(40, 16, fill=(210, 40, 40, 255))
    emb_e92 = g.Image(40, 16, fill=(40, 120, 220, 255))
    emb_370z = g.Image(40, 16, fill=(200, 200, 200, 255))
    plates = {
        "NIS_370Z_10": emb_370z,
        "BMW_E36M3_97": emb_e36,
        "BMW_M3_08": emb_e92,
        "BMW_M3Copy_08": g.Image(40, 16, bytes(emb_e92.px)),
    }

    wide, wide_glyphs, wnotes = g.plan_wide_glyphs(cars, texts, makes, models, lambda _m: None, plates=plates)
    assert "ModelGlyph" not in wide["NIS_370Z_10"]  # vanilla stock plate untouched
    c_e36 = wide["BMW_E36M3_97"]["ModelGlyph"]
    c_e92 = wide["BMW_M3_08"]["ModelGlyph"]
    c_copy = wide["BMW_M3Copy_08"]["ModelGlyph"]
    c_fb = wide["BMW_NoEmblem_99"]["ModelGlyph"]
    assert c_e36 != c_e92  # distinct generation emblems get separate codes
    assert c_e92 == c_copy  # identical emblem images share one code
    assert wide_glyphs[c_e36].px == emb_e36.px and wide_glyphs[c_e36].kind == "plate"
    assert wide_glyphs[c_e92].px == emb_e92.px
    assert wide_glyphs[c_fb].w > 0 and wide_glyphs[c_fb].kind == "plate"  # typeset fallback
    assert set(wnotes["emblem_plates"]) == {"BMW_E36M3_97", "BMW_M3_08", "BMW_M3Copy_08"}

    one, one_glyphs, onotes = g.plan_glyphs(
        cars, texts, makes, models, [212, 213, 245, 252], lambda _m: None, plates=plates
    )
    assert one["NIS_370Z_10"]["Model"] == 220
    assert one_glyphs[one["BMW_E36M3_97"]["Model"]].px == emb_e36.px
    assert "BMW_E36M3_97" in onotes["emblem_plates"]
    assert "BMW_NoEmblem_99" not in onotes["emblem_plates"]


def test_emblem_selection_rejects_maker_logo_wordmark_and_symmetric_hardware():
    """Maker logo bands, maker wordmarks (even when make appears inside model), mirror-symmetric
    rear hardware, and single-letter fragments are rejected; left+right model+trim scripts combine."""
    # 1. Mirror-symmetric rear hardware pair -> rejected (None)
    cap = np.zeros((24, 48, 4), dtype=np.uint8)
    cap[4:20, 6:42] = (180, 180, 180, 255)
    sym_clusters = [
        _make_cluster(cap, "rear_left", w_cm=10.0, h_cm=4.0, pos=(-0.40, 0.65, 2.0)),
        _make_cluster(cap, "rear_right", w_cm=10.0, h_cm=4.0, pos=(0.40, 0.65, 2.0)),
    ]
    assert g._select_emblem_plate(sym_clusters, "ASTON MARTIN", "V12 ZAGATO") is None

    # 2. Maker wordmark ("TOYOTA") on left + model ("AYGO") on right -> picks "AYGO" only
    toyota_rgba = _word_rgba("TOYOTA")
    aygo_rgba = _word_rgba("AYGO")
    res = g._select_emblem_plate(
        [
            _make_cluster(toyota_rgba, "rear_left", w_cm=12.0, h_cm=2.2, pos=(-0.40, 0.70, 2.0)),
            _make_cluster(aygo_rgba, "rear_right", w_cm=12.0, h_cm=2.4, pos=(0.40, 0.70, 2.0)),
        ],
        "TOYOTA",
        "AYGO",
    )
    assert res is not None and res.w <= 98 and res.h <= 34
    assert g._word_match_score(res.array(), "AYGO") > g._word_match_score(res.array(), "TOYOTA")

    # 3. Make name appearing inside model ("1999 LOTUS ELISE SPORT") still rejects standalone "LOTUS"
    lotus_rgba = _word_rgba("LOTUS")
    assert (
        g._select_emblem_plate(
            [_make_cluster(lotus_rgba, "rear_left", w_cm=16.0, h_cm=2.8, pos=(-0.35, 0.70, 2.0))],
            "LOTUS",
            "1999 LOTUS ELISE SPORT",
        )
        is None
    )

    # 4. Vertical ForzaUI maker logo (symbol over wordmark) splits cleanly and rejects matching band
    stacked_logo = g.Image(120, 90)
    sym = g.Image(40, 30, fill=(210, 210, 210, 255))
    word_im = g.Image.from_array(_word_rgba("ACURA")).fit(110, 24)
    stacked_logo.paste(sym, 40, 5)
    stacked_logo.paste(word_im, 5, 55)
    parts = g._split_logo_parts(stacked_logo)
    assert len(parts) >= 3
    assert max(g._logo_similarity(_word_rgba("ACURA"), p) for p in parts) >= 0.65

    # 5. Non-maker left+right model+trim badges combine side-by-side ("FOCUS" + "ST")
    focus_rgba = _word_rgba("FOCUS")
    st_rgba = _word_rgba("ST", color=(220, 40, 40))
    combined = g._select_emblem_plate(
        [
            _make_cluster(focus_rgba, "rear_left", w_cm=15.0, h_cm=2.2, pos=(-0.45, 0.75, 2.0)),
            _make_cluster(st_rgba, "rear_right", w_cm=8.0, h_cm=3.0, pos=(0.45, 0.75, 2.0)),
        ],
        "FORD",
        "FOCUS ST",
    )
    assert combined is not None and combined.w == 98 and combined.h <= 34
    # Red accent of "ST" survives on the right side of the combined plate
    right_half = combined.array()[:, combined.w // 2 :]
    assert int((right_half[..., 0].astype(int) - right_half[..., 2].astype(int)).max()) > 80

    # 6. Side-only coachbuilder badge rejected, model-verified side badge accepted
    assert (
        g._select_emblem_plate(
            [_make_cluster(_word_rgba("PININFARINA"), "side_fender", w_cm=14.0, h_cm=2.0, pos=(0.90, 0.50, -0.5))],
            "FERRARI",
            "599 GTB FIORANO",
        )
        is None
    )
    s2k = g._select_emblem_plate(
        [_make_cluster(_word_rgba("S 2000"), "side_fender", w_cm=19.0, h_cm=2.8, pos=(0.82, 0.46, -0.55))],
        "HONDA",
        "S2000",
    )
    assert s2k is not None and s2k.w == 98 and s2k.h <= 34


def test_emblem_styling_lifts_dark_chrome_and_preserves_color():
    """Near-black neutral chrome emblems (high HSV S, low chroma) lift into vanilla vehicles_font
    luminance range; bright colored emblems preserve their authentic hue."""
    # Near-black metallic (RGB 8, 6, 9 has HSV S = 0.33 but chroma = 3 -> monochrome chrome!)
    dark = np.zeros((24, 60, 4), dtype=np.uint8)
    dark[4:20, 4:56] = (8, 6, 9, 255)
    styled = g._style_emblem_plate(dark)
    on = styled[..., 3] >= 128
    lum = 0.299 * styled[on, 0] + 0.587 * styled[on, 1] + 0.114 * styled[on, 2]
    assert float(np.median(lum)) > 170.0
    # Top row brighter than bottom row (matches vanilla vehicles_font studio vertical profile)
    assert float(styled[4, 30, 0]) > float(styled[19, 30, 0])

    # Vibrant red badge keeps red hue intact
    red = np.zeros((24, 60, 4), dtype=np.uint8)
    red[4:20, 4:56] = (210, 30, 30, 255)
    styled_red = g._style_emblem_plate(red)
    assert int(styled_red[12, 30, 0]) >= 200 and int(styled_red[12, 30, 2]) <= 40


def test_emblem_3d_clustering_and_pca_normal():
    """Letters 1.5 cm apart merge; a keyhole 3.0 cm away stays separate; PCA normal recovers +Z."""
    # Two coplanar triangles 1.5 cm apart on z = 2.0, plus a separate triangle 3.2 cm away
    t0 = [[0.00, 0.00, 2.0], [0.02, 0.00, 2.0], [0.01, 0.02, 2.0]]
    t1 = [[0.035, 0.00, 2.0], [0.055, 0.00, 2.0], [0.045, 0.02, 2.0]]  # 1.5 cm gap from t0
    t2 = [[0.090, 0.00, 2.0], [0.110, 0.00, 2.0], [0.100, 0.02, 2.0]]  # 3.5 cm gap from t1
    tris = np.array([t0, t1, t2], dtype=np.float64)
    groups = sorted(sorted(gr) for gr in g._cluster_triangles_3d(tris))
    assert groups == [[0, 1], [2]]

    vn = np.array([[0.0, 0.0, 1.0], [0.0, 0.2, 0.98]], dtype=np.float64)
    areas = np.array([0.0002, 0.0002], dtype=np.float64)
    normal = g._pca_surface_normal(tris[:2], vn, areas)
    assert normal is not None and float(normal[2]) > 0.99
