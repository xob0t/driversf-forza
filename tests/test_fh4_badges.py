"""Synthetic FH4 maker swatches through package and HUD installation."""

import sqlite3
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.test_dsfcar import car_sp, dds

from dsfforza.build import car_gui, dsfcar, fh4
from dsfforza.formats import fh4_db, xds
from dsfforza.game import fh4_badges
from dsfforza.game import gui_assets as gui

LARGE = r"game:\Media\Stripped\RC21\L_Manu_Logo_XYZ.swatchbin"
SMALL = "game:/Media/Stripped/RC2/Manu_Logo_XYZ.swatchbin"
SPEC = fh4.Spec("ABC_Car_10", 7, "Example", "Car", 2010, 205, (225, 50, 16), "A", "test", None, None)


def swatch(colour=(128, 64, 32, 128)):
    # BC7 mode 6, equal endpoints with zero p-bits, all indices zero.
    def block(rgba):
        bits = 1 << 6
        for i, value in enumerate(rgba):
            bits |= ((value >> 1) * 129) << (7 + 14 * i)
        return bits.to_bytes(16, "little")

    pixels = block((0, 0, 0, 0)) + block(colour) * 2
    header = bytearray(140)
    struct.pack_into("<4sHHIII", header, 0, b"burG", 257, 0, 140, 140 + len(pixels), 1)
    struct.pack_into("<4sHHIIII", header, 20, b"BCXT", 0, 1, 44, 140, len(pixels), len(pixels))
    struct.pack_into("<4sHH", header, 44, b"HCXT", 88 << 4, 8)
    struct.pack_into("<II", header, 52 + 24, 12, 4)
    header[52 + 38] = 1
    struct.pack_into("<I8xI", header, 52 + 64, 9, len(pixels))
    return bytes(header) + pixels


class MakerBadges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cars = self.root / "media/cars"
        self.stripped = self.cars.parent / "stripped"
        self.stripped.mkdir(parents=True)
        self.database = self.root / "export.sqlite"
        db = sqlite3.connect(self.database)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE Data_Car(Id, MediaName, Year, MakeID, FrontTireWidthMM, FrontTireAspect,
                FrontWheelDiameterIN, RearTireWidthMM, RearTireAspect, RearWheelDiameterIN);
            INSERT INTO Data_Car VALUES (7, 'abc_car_10', 2010, 42, 225, 50, 16, 225, 50, 16);
            CREATE TABLE List_CarMake(ID INTEGER PRIMARY KEY, IconPath, IconPathLarge);
            INSERT INTO List_CarMake VALUES (7, 'wrong', 'wrong');
        """)
        db.execute("INSERT INTO List_CarMake VALUES (42, ?, ?)", (SMALL, LARGE))
        db.commit()
        self.db = db

    def icons(self):
        with fh4_db.connect(self.database) as db:
            return fh4_db.maker_icons(db, SPEC.media, SPEC.ordinal)

    def archive(self, name, icon, data):
        with zipfile.ZipFile(self.stripped / name, "w") as z:
            z.writestr(icon.replace("\\", "/").split("/")[-1].lower(), data)

    def test_lookup_by_car_and_make_id_in_partial_exports(self):
        self.assertEqual(self.icons(), (LARGE, SMALL))
        self.db.executescript("ALTER TABLE List_CarMake DROP COLUMN IconPathLarge")
        self.assertEqual(self.icons(), (SMALL,))
        self.db.executescript("DELETE FROM List_CarMake WHERE ID=42")
        self.assertEqual(self.icons(), ())
        self.db.executescript("DROP TABLE List_CarMake")
        self.assertEqual(self.icons(), ())

    def test_decode_unpremultiplies_before_trimming_and_resizing(self):
        logo = fh4_badges.decode_logo(swatch())
        self.assertEqual((logo.w, logo.h), (8, 4))
        self.assertEqual(logo.array()[0, 0].tolist(), [255, 127, 63, 128])
        self.assertIsNone(fh4_badges.decode_logo(swatch((0, 0, 0, 0))))
        self.assertIsNone(fh4_badges.decode_logo(swatch()[:-1]))

    def test_unsupported_or_empty_members_try_the_other_icon(self):
        self.archive("RC2.zip", SMALL, swatch())
        for offset in (52 + 48, 52 + 64, 52 + 76):
            with self.subTest(offset=offset):
                wrong = bytearray(swatch())
                wrong[offset] += 1
                self.assertIsNone(fh4_badges.decode_logo(wrong))
                self.archive("RC21.zip", LARGE, wrong)
                self.assertEqual(fh4_badges.maker_logo(self.cars, self.icons()).px, fh4_badges.decode_logo(swatch()).px)
        self.archive("RC21.zip", LARGE, swatch((0, 0, 0, 0)))
        self.assertIsNotNone(fh4_badges.maker_logo(self.cars, self.icons()))
        self.assertIsNone(fh4_badges.maker_logo(self.cars, (SMALL.replace("RC2", "../stripped/RC2"),)))

    def test_archive_order_and_missing_art(self):
        icons = self.icons()
        self.assertIsNone(fh4_badges.maker_logo(self.cars, icons))
        self.archive("RC2HiRes.zip", SMALL, swatch((128, 0, 0, 128)))
        self.archive("RC21.zip", LARGE, swatch((0, 128, 0, 128)))
        self.archive("RC21HiRes.zip", LARGE, swatch((0, 0, 128, 128)))
        for channel, path in enumerate(("RC21HiRes.zip", "RC21.zip", "RC2HiRes.zip")):
            logo = fh4_badges.maker_logo(self.cars, icons)
            self.assertEqual(logo.array()[0, 0, 2 - channel], 255)
            (self.stripped / path).write_bytes(b"broken")
        self.assertIsNone(fh4_badges.maker_logo(self.cars, icons))

    def test_package_card_and_hud(self):
        self.archive("RC21HiRes.zip", LARGE, swatch())
        self.check_package(gui.badge_glyph(fh4_badges.decode_logo(swatch())))

    def test_package_without_maker_archives_keeps_text_badge(self):
        self.check_package(gui.badge_glyph(gui.maker_badge("EXAMPLE")))

    def check_package(self, expected):
        out = self.root / "build"
        out.mkdir()
        (out / "report.json").write_text("{}", encoding="utf-8")
        with (
            patch.object(gui, "vanilla_backdrop_with_coverage", return_value=(None, None)),
            patch.object(fh4, "emblem", return_value=dds()),
            patch.object(fh4, "run", return_value=(None, None, {})),
            patch.object(fh4.car_package, "make_bytes", return_value=(1, car_sp(out / "car.sp"))),
            patch.object(gui, "render_car"),
            patch.object(fh4, "template"),
            patch.object(gui, "finish_picture", return_value=dds()) as finish,
        ):
            fh4.build_package(self.cars, out, SPEC, self.database)
        (path,) = (out / "packages").glob("*.dsfcar")
        self.assertEqual(dsfcar.validate(path), [])
        manifest, _, images = dsfcar.read(path)
        badge = finish.call_args.args[1]
        self.assertEqual(badge.kind, "badge")
        self.assertEqual(badge.px, expected.px)
        self.assertEqual(xds.png_rgba(images[dsfcar.BADGE]), (expected.w, expected.h, expected.px))
        (out / dsfcar.BADGE).write_bytes(images[dsfcar.BADGE])
        cars = [{"id": i, "manifest": manifest, "folder": out} for i in (1, 2)]
        with patch.object(gui, "vanilla_codes", return_value=({}, {})):
            hud, glyphs, _, _ = car_gui.plan(cars, {}, set(), set(), emblem=set())
        code = hud[1]["ManufacturerGlyph"]
        self.assertEqual(code, hud[2]["ManufacturerGlyph"])
        self.assertEqual(glyphs[code].px, badge.px)
        self.assertEqual(gui.glyph_offset(glyphs[code]), ((gui.CELL - badge.w) // 2, gui.CELL - badge.h))
        with patch.object(gui, "vanilla_codes", return_value=({"EXAMPLE": (65, "ID:123")}, {})):
            hud, glyphs, _, _ = car_gui.plan(cars, {}, set(), set(), emblem=set())
        self.assertEqual(hud[1]["Manufacturer"], 65)
        self.assertNotIn("ManufacturerGlyph", hud[1])
        self.assertFalse(glyphs)
