"""Nameplate stroke font (gui_assets.text_plate): every character of the
roster's model names draws, accented letters as their base letter plus the
mark (research/gui-assets.md, "Accented letters on the nameplates")."""

from __future__ import annotations

import os
import struct
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from dsfforza.game import gui_assets as g
from dsfforza.game import plate_fonts as pf

# A right triangle with width 0.5 em and height 1 em. The signed x coordinate
# must be nonzero, as in the source faces. A constant positive v fills it.
_POINTS = [(0.5, 0, 0, 1), (1, 0, 0, 1), (0.5, 1, 0, 1)]


def xbox_dt():
    data = bytearray(244)
    data[:4] = b"CAFF"
    data[128:133] = b"vfont"
    struct.pack_into(">I", data, 0x60, len(data) - 128)
    struct.pack_into(">IIIfff11i", data, 136, 24, 3, 3, 0.25, 14, 1, *([0] * 9), 1000, 65)
    struct.pack_into(">IfHHIIIIfff", data, 200, 65, 0.75, 0xFFFF, 0, 0, 3, 0, 1, 0, 0, 0)
    return bytes(data) + np.array(_POINTS, ">f2").tobytes() + struct.pack(">3H", 0, 1, 2)


def _write_vfont(path):
    header = bytearray(196)
    header[:9] = b"Horizon_A"
    struct.pack_into("<4Hfff", header, 128, 2, 1, 1, 1, 0.25, 0, 1)
    page = struct.pack("<III", 32, 0, 0)
    header += struct.pack("<IfHHI12x", 32, 0.25, 0, 0, 0)
    header += struct.pack("<IfHHI12x", 65, 0.75, 3, 3, len(page))
    page += struct.pack("<III", 65, 3, 3) + np.array(_POINTS, "<f2").tobytes() + struct.pack("<3H", 0, 1, 2)
    header += struct.pack("<IIfIII", 65, 65, -0.125, 2, len(page), 2)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Horizon_A.vfont", header)
        z.writestr("Horizon_A.vfont0", page)


def test_xbox_face_ink_fit_and_fallback():
    face = pf.read_xbox(xbox_dt(), "FH1")
    assert [x for x, _ in face.layout("a A")] == [0, 1]
    assert [x for x, _ in face.layout("A\xa0A")] == [0, 1]
    a = g.nameplate("a", face=face)
    assert (a.w, a.h) == (17, 34)
    assert a.array()[-1, 0].tolist() == [233, 233, 233, 255]
    assert a.array()[0, -1, 3] == 0
    assert ((a.array()[:, :, 3] > 0) & (a.array()[:, :, 3] < 255)).any()
    # The full line is 4.5 em long. Narrowing the box scales both axes together.
    line = g.nameplate("A A A A A", 90, 34, face=face)
    assert (line.w, line.h) == (90, 20)
    assert g.nameplate("AB", face=face).px == g.nameplate("AB").px
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, DSFFORZA_CACHE_DIR=tmp):
        assert pf.xbox_face("FM4", []) is None
        path = Path(tmp) / "fm4/dash_media/fonts/d_vector_aa.dt"
        path.parent.mkdir(parents=True)
        path.write_bytes(xbox_dt())
        assert pf.xbox_face("FM4", []).gray == 255


def test_fh4_ui_font_and_kerning():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Fonts.zip"
        assert pf.fh4_face(path) is None
        _write_vfont(path)
        face = pf.fh4_face(path)
        assert [x for x, _ in face.layout("aa a")] == [0, 0.625, 1.625]
        plate = g.nameplate("aa", max_h=32, face=face)
        assert (plate.w, plate.h) == (36, 32)
        assert plate.array()[-1, 0].tolist() == [255, 255, 255, 255]
        assert plate.array()[-1, 20, 3] == 255
        path.write_bytes(b"invalid")
        assert pf.fh4_face(path) is None


def test_fh4_picture_and_plate_use_same_source_pixels():
    from dsfforza.build import dsfcar, fh4
    from dsfforza.formats import xds

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(g, "maker_badge", return_value=g.Image(4, 4, fill=(255, 255, 255, 255))),
        mock.patch.object(g, "render_car"),
        mock.patch.object(g, "finish_picture") as finish,
        mock.patch.object(fh4, "template"),
    ):
        path = Path(tmp) / "Fonts.zip"
        _write_vfont(path)
        spec = SimpleNamespace(make="TEST", model="aa")
        for fonts in (path, None):
            images = fh4.images(Path(tmp), None, spec, b"", fonts=fonts)
            direct = finish.call_args.args[2]
            assert direct.px == g.nameplate("AA", face=pf.fh4_face(path) if fonts else None).px
            assert xds.png_rgba(images[dsfcar.PLATE]) == (direct.w, direct.h, direct.px)
            # Exercise the garage compositor's actual cell coordinates, including the
            # offline fallback. An untagged image is bottom-aligned like a maker badge.
            layer = g._glyph_layer(None, direct)
            x = g.PLATE_CELL[0] + (g.CELL - direct.w) // 2
            y = g.PLATE_CELL[1] + round(g.PLATE_CENTRE_Y - direct.h / 2)
            np.testing.assert_array_equal(
                layer.crop(x, y, x + direct.w, y + direct.h).array()[:, :, 3], direct.array()[:, :, 3]
            )


def test_quad_coverage_matches_fh4_shader():
    from dsfforza.convert import fh4_gauges as fg

    triangles = np.array([[(0.5, 0, -1, 1), (1, 0, 1, 1), (0.75, 1, 0, -1)]], float)
    glyph = fg._Glyph(0.75, triangles)
    font = fg._Font("DG2_LCD", 1, {"A": glyph}, set())
    args = {"left": 0, "top": 0, "width": 16, "size": 32, "align": "Center", "scale_x": 1}
    expected = fg._vfont_coverage(font, "A", (0, 0, 16, 32), **args, opacity=1, scale=1)
    assert np.any((expected > 0) & (expected < 1))
    xy = np.stack(fg._vfont_glyph_xy(font, "A", **args)[:2], axis=-1)
    np.testing.assert_allclose(pf._fh4_coverage(xy, triangles, 16, 32), expected)


def test_same_model_different_faces_keep_their_own_glyphs():
    from dsfforza.build.pack_reuse import PictureCache

    games = ["FM4", "FH1", "FM4"]
    cars = [{"media": str(i), "game": game} for i, game in enumerate(games)]
    texts = {c["media"]: {"make": "TEST", "model": "A", "family": None} for c in cars}
    makes = {"TEST": (33, "ID:1")}
    with mock.patch.object(pf, "xbox_face", side_effect=lambda game, _: pf.read_xbox(xbox_dt(), game)):
        plates = g.resolve_nameplates(texts, {}, None, {}, cars=cars)
    assert plates["0"] is plates["2"]
    assert plates["0"].cache_key() != plates["1"].cache_key()
    assert plates["0"].cache_key() != g.Nameplate("text", g.nameplate("A")).cache_key()
    with tempfile.TemporaryDirectory() as tmp:
        cache = PictureCache(SimpleNamespace(out_dir=Path(tmp), keys={"0": "same car"}))
        car = {"media": "0", "spool_id": 1}
        keys = [cache.key(car, {"plate": key}) for key in ("text", plates["0"].cache_key(), plates["1"].cache_key())]
        assert len(set(keys)) == 3
    narrow, _, notes = g.plan_glyphs(cars, texts, makes, {}, [212, 213], None, resolved=plates)
    wide, _, wide_notes = g.plan_wide_glyphs(cars, texts, makes, {}, None, resolved=plates)
    assert not notes["emblem_plates"] and not wide_notes["emblem_plates"]
    for codes, key in [(narrow, "Model"), (wide, "ModelGlyph")]:
        assert codes["0"][key] == codes["2"][key] != codes["1"][key]


# Model names of tools/batches/all.txt with a character the font used to skip.
ROSTER_NAMES = (
    "REVENTÓN",
    "REVENTÓN ROADSTER",
    "MURCIÉLAGO LP 670-4 SV",
    "TT COUPÉ 3.2 QUATTRO",
    "135I COUPÉ",
    "JOHN COOPER WORKS COUPÉ",
    "V12 ZAGATO (VILLA D\N{RIGHT SINGLE QUOTATION MARK}ESTE)",
    "#1 PETRONAS TOM'S SC430",
    "CEE'D",
)


def test_roster_names_draw_every_character():
    for name in ROSTER_NAMES:
        assert g.missing_glyphs(name) == "", name


def test_latin_letters_draw():
    """Latin-1 Supplement and Latin Extended-A: every letter, upper-cased as
    text_plate does, is a stroke glyph or a base letter with known marks."""
    letters = [chr(c) for c in [*range(0xC0, 0x100), *range(0x100, 0x180)] if chr(c).isalpha()]
    assert [c for c in letters if g.missing_glyphs(c)] == []
    assert g.missing_glyphs("A\N{CJK UNIFIED IDEOGRAPH-4E2D}B\N{GREEK CAPITAL LETTER OMEGA}") == (
        "\N{CJK UNIFIED IDEOGRAPH-4E2D}\N{GREEK CAPITAL LETTER OMEGA}"
    )


def test_accent_is_a_mark_over_the_same_letters():
    plain, accented = g._text_plate("REVENTON", 40, 0.22), g._text_plate("REVENTÓN", 40, 0.22)
    extra = accented.h - plain.h
    assert extra > 0  # room above the letters for the acute
    cell = 40 / 9
    below = round(1.2 * cell)  # rows from here on are clear of the mark and its outline
    a = accented.array()[extra + below :, : plain.w].astype(int)
    b = plain.array()[below:].astype(int)
    assert np.abs(a - b).max() <= 1
    # The mark: opaque pixels above the letters, over the O only (7th of 8 letters).
    top = np.flatnonzero((accented.array()[:extra, :, 3] > 128).any(axis=0))
    assert len(top) and top[0] > accented.w * 0.6


def test_marks_below_and_ligatures():
    plain, cedilla = g._text_plate("CA", 40, 0.22), g._text_plate("ÇA", 40, 0.22)
    assert cedilla.h > plain.h
    assert (cedilla.array()[plain.h :, :, 3] > 128).any()
    assert g.text_plate("Ĳ").w == g.text_plate("IJ").w


def test_plate_size_of_an_accented_name():
    """The extra room is above the letters only: a one-line name the width fits keeps
    its letters' size, and a name splits into two lines exactly as without the
    accent. A two-line plate the height fits comes out about 16 % smaller."""
    for name, scale in (("REVENTÓN", 1), ("MURCIÉLAGO", 1), ("REVENTÓN ROADSTER", 0.84), ("TT COUPÉ S-LINE", 0.84)):
        ascii_name = name.replace("Ó", "O").replace("É", "E")
        a, b = g.nameplate(name), g.nameplate(ascii_name)
        assert abs(a.w - b.w * scale) <= 2 and a.h >= b.h, name
