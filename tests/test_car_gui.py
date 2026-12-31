"""car_gui: what the car packages get in the generated GUI files (plan), string and code
allocation, png_rgba; synthetic inputs, no game data."""

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import car_gui
from dsfforza.formats import xds
from dsfforza.game import gui_assets


def png_filtered(width: int, height: int, rgba: bytes) -> bytes:
    """An RGBA PNG whose rows use filters 0..4 in turn (as other encoders write them)."""
    stride, rows, prev = width * 4, b"", bytearray(width * 4)
    for y in range(height):
        line = bytearray(rgba[y * stride : (y + 1) * stride])
        f = y % 5
        out = bytearray(stride)
        for i in range(stride):
            a = line[i - 4] if i >= 4 else 0
            b = prev[i]
            c = prev[i - 4] if i >= 4 else 0
            if f == 0:
                pred = 0
            elif f == 1:
                pred = a
            elif f == 2:
                pred = b
            elif f == 3:
                pred = (a + b) // 2
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else b if pb <= pc else c
            out[i] = (line[i] - pred) & 255
        rows += bytes([f]) + bytes(out)
        prev = line

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


class PngTest(unittest.TestCase):
    def test_round_trip_and_filters(self):
        rng = np.random.default_rng(5)
        px = bytes(rng.integers(0, 256, 7 * 6 * 4, dtype=np.uint8))
        self.assertEqual(xds.png_rgba(xds.png_bytes(7, 6, bytearray(px))), (7, 6, bytearray(px)))
        self.assertEqual(xds.png_rgba(png_filtered(7, 6, px)), (7, 6, bytearray(px)))
        with self.assertRaises(ValueError):
            xds.png_rgba(b"GIF89a")

    def test_rgb_png_helpers_round_trip(self):
        from dsfforza.convert.cockpit import previews
        from dsfforza.formats import vehicle_mesh as vm
        from dsfforza.harness import lights_diff, vncshot

        rng = np.random.default_rng(7)
        rgb = bytearray(rng.integers(0, 256, 8 * 6 * 3, dtype=np.uint8).tobytes())
        with tempfile.TemporaryDirectory() as tmp:
            p_vm = Path(tmp) / "vm.png"
            vm.write_png(p_vm, 8, 6, rgb)
            self.assertEqual(lights_diff.read_png(p_vm), (8, 6, rgb))
            w, rows = previews._read_png_rows(p_vm)
            self.assertEqual((w, b"".join(rows)), (8, bytes(rgb)))
            p_vnc = Path(tmp) / "vnc.png"
            vncshot.write_png(p_vnc, 8, 6, rows)
            self.assertEqual(lights_diff.read_png(p_vnc), (8, 6, rgb))
        # Exact integer-floor box average on random non-divisible dimensions (matches original loop).
        for w, h, scale in ((8, 6, 2), (17, 13, 3), (20, 16, 4)):
            data = bytearray(rng.integers(0, 256, w * h * 3, dtype=np.uint8).tobytes())
            W, H = w // scale, h // scale
            want = bytearray(W * H * 3)
            n = scale * scale
            for y in range(H):
                for x in range(W):
                    r = g = b = 0
                    for dy in range(scale):
                        row = ((y * scale + dy) * w + x * scale) * 3
                        for dx in range(scale):
                            i = row + dx * 3
                            r += data[i]
                            g += data[i + 1]
                            b += data[i + 2]
                    o = (y * W + x) * 3
                    want[o : o + 3] = bytes((r // n, g // n, b // n))
            self.assertEqual(lights_diff.shrink(w, h, data, scale), (W, H, want))


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # A maker and a model DSF has; vanilla strings up to 700001, one of ours ("BMW").
        self.makes = {"NISSAN": (54, "ID:242768")}
        self.models = {("NISSAN", "370Z"): (10, "ID:240000")}
        self.strings = {242768: "NISSAN", 240000: "370Z", 700000: "BMW", 700001: "SOMETHING"}
        patcher = mock.patch.object(gui_assets, "vanilla_codes", return_value=(self.makes, self.models))
        patcher.start()
        self.addCleanup(patcher.stop)

    def car(self, i: int, media: str, make: str, model: str, *, images: bool = True) -> dict:
        folder = self.tmp / media
        folder.mkdir()
        if images:
            (folder / "badge.png").write_bytes(xds.png_bytes(4, 3, bytearray(48)))
            (folder / "plate.png").write_bytes(xds.png_bytes(5, 2, bytearray(40)))
            (folder / "picture.dds").write_bytes(b"DDS " + bytes(124))
        manifest = {"names": {"maker_group": make, "model": model, "family": None}, "source": {"media": media}}
        return {"id": i, "key": f"forza.fh1.{media}", "manifest": manifest, "folder": folder}

    def test_extended_garage_hud(self):
        # Share image fixtures. Distinct media and model strings must still
        # get their own garage entries, picture lookups and glyph codes.
        folder = self.car(1, "fixture", "MAKE", "MODEL")["folder"]
        cars = []
        for i in range(153, 2201):
            names = {"maker_group": f"Maker{i % 64}", "model": f"Model{i}"}
            cars.append({"id": i, "key": f"forza.fh4.car_{i}", "folder": folder, "manifest": {"names": names}})
        hud, glyphs, _, pictures = car_gui._plan_entries(cars, self.strings, {300}, set(self.strings), emblem=set())
        self.assertEqual(len(hud), 2048)
        self.assertEqual(len(pictures), 2048)
        self.assertEqual(len(glyphs), 2048 + 64)
        self.assertEqual(hud[2200]["Picture1"], "dsfforza_car_2200")
        self.assertEqual(len({e["ModelGlyph"] for e in hud.values()}), 2048)

    def test_plan(self):
        cars = [
            self.car(3, "NIS_370Z_10", "NISSAN", "370Z"),
            self.car(1, "BMW_M3_91", "BMW", "M3"),
            self.car(2, "BMW_M5_95", "BMW", "M5"),
            self.car(4, "XYZ_Car_10", "XYZ", "CAR", images=False),
        ]
        used_codes = {65, 256, 300}  # the font's: new 16-bit codes go past 300
        hud, glyphs, strings, pictures = car_gui.plan(
            cars, self.strings, used_codes, set(self.strings), emblem={c["id"] for c in cars}
        )
        # A vanilla maker and model: the game's badge and plate, no glyphs or strings.
        self.assertEqual(hud[3]["Manufacturer"], 54)
        self.assertEqual(hud[3]["ModelName"], "ID:240000")
        self.assertNotIn("ManufacturerGlyph", hud[3])
        # BMW: one badge for both cars, the ManufacturerName ID the files already had.
        self.assertEqual(hud[1]["ManufacturerGlyph"], 301)
        self.assertEqual(hud[2]["ManufacturerGlyph"], 301)
        self.assertEqual(hud[1]["ManufacturerName"], "ID:700000")
        self.assertEqual((hud[1]["ModelGlyph"], hud[2]["ModelGlyph"]), (302, 303))
        self.assertEqual(glyphs[301].kind, "badge")
        self.assertEqual(glyphs[302].kind, "plate")
        self.assertEqual((glyphs[302].w, glyphs[302].h), (5, 2))
        # New strings skip the IDs in use; the maker list gets the badge's one-character string.
        self.assertEqual(hud[1]["ModelName"], "ID:700002")
        self.assertEqual(strings[700002], "M3")
        self.assertEqual(strings[gui_assets.GLYPH_STRING_BASE + 301], chr(301))
        self.assertNotIn(700000, strings)
        # No images: names only.
        self.assertNotIn("ManufacturerGlyph", hud[4])
        self.assertNotIn("Picture1", hud[4])
        self.assertIn("ManufacturerName", hud[4])
        self.assertEqual(sorted(pictures), ["dsfforza_bmw_m3_91", "dsfforza_bmw_m5_95", "dsfforza_nis_370z_10"])
        self.assertEqual(hud[1]["Picture1"], "dsfforza_bmw_m3_91")
        self.assertTrue(all(e[gui_assets.EMBLEM_FIELD] == 1 for e in hud.values()))
        hud, *_ = car_gui.plan(cars[:1], self.strings, used_codes, set(self.strings), emblem=set())
        self.assertNotIn(gui_assets.EMBLEM_FIELD, hud[3])

    def test_family_plate(self):
        """Format 1 archives predating source.plate_source keep the old family fallback."""
        self.models[("NISSAN", "SKYLINE")] = (11, "ID:240001")
        car = self.car(5, "NIS_SkylineX_99", "NISSAN", "SKYLINE GT-R X")
        car["manifest"]["names"]["family"] = "Skyline"
        hud, *_ = car_gui.plan([car], self.strings, set(), set(self.strings), emblem=set())
        self.assertEqual((hud[5]["Model"], hud[5]["ModelName"]), (11, "ID:240001"))

    def test_same_model_distinct_artwork(self):
        cars = [
            self.car(1, "PON_A", "PONTIAC", "GTO"),
            self.car(2, "MIT_B", "MITSUBISHI", "GTO"),
            self.car(3, "PON_C", "PONTIAC", "GTO"),
            self.car(4, "PON_D", "PONTIAC", "GTO", images=False),
        ]
        # Same size and label, different pixels. The third is a copy of the first.
        (cars[1]["folder"] / "plate.png").write_bytes(xds.png_bytes(5, 2, bytearray(range(40))))
        hud, paths, *_ = car_gui._plan_entries(cars[::-1], {}, set(), set(), emblem=set())
        a, b = hud[1]["ModelGlyph"], hud[2]["ModelGlyph"]
        self.assertEqual(hud[1]["ModelName"], hud[2]["ModelName"])
        self.assertNotEqual(a, b)
        self.assertEqual(hud[3]["ModelGlyph"], a)
        self.assertNotIn("ModelGlyph", hud[4])
        self.assertEqual(paths[a], ("plate", cars[0]["folder"] / "plate.png"))
        self.assertEqual(paths[b], ("plate", cars[1]["folder"] / "plate.png"))
        _, glyphs, *_ = car_gui.plan(cars, {}, set(), set(), emblem=set())
        self.assertEqual(glyphs[a].px, bytearray(40))
        self.assertEqual(glyphs[b].px, bytearray(range(40)))

    def test_normalized_stock_plate_and_cross_maker_isolation(self):
        self.makes["LAMBORGHINI"] = (49, "ID:242764")
        self.makes["RUF"] = (59, "ID:242774")
        self.models[("LAMBORGHINI", "MURCIÉLAGO LP670-4 SV")] = (207, "ID:242880")
        self.models[("RUF", "CTR YELLOW BIRD")] = (237, "ID:242891")
        self.models[("NISSAN", "GT-R")] = (221, "ID:242887")
        cars = [
            self.car(10, "LAM_LP6704SV_10", "LAMBORGHINI", "MURCIÉLAGO LP 670-4 SV"),
            self.car(11, "RUF_Yellowbird_87", "RUF", "CTR YELLOWBIRD"),
            self.car(12, "ULT_GTR_12", "ULTIMA", "GTR"),
        ]
        hud, glyphs, *_ = car_gui.plan(cars, self.strings, set(), set(self.strings), emblem=set())
        self.assertEqual((hud[10]["Model"], hud[10]["ModelName"]), (207, "ID:242880"))
        self.assertNotIn("ModelGlyph", hud[10])
        self.assertEqual((hud[11]["Model"], hud[11]["ModelName"]), (237, "ID:242891"))
        self.assertNotIn("ModelGlyph", hud[11])
        self.assertNotIn("Model", hud[12])
        self.assertIn("ModelGlyph", hud[12])
        self.assertIn(hud[12]["ModelGlyph"], glyphs)

    def test_maker_badge_prefers_canonical_then_newer_game_then_id(self):
        def make_car(cid: int, media: str, maker_group: str, game: str | None, *, with_badge: bool = True) -> dict:
            folder = self.tmp / f"{cid}_{media}"
            folder.mkdir()
            if with_badge:
                (folder / "badge.png").write_bytes(xds.png_bytes(4, 3, bytearray([cid % 256] * 48)))
            source = {"media": media}
            if game is not None:
                source["game"] = game
            return {
                "id": cid,
                "key": f"forza.{(game or 'other').lower()}.{media}",
                "manifest": {
                    "names": {"maker_group": maker_group, "model": f"M{cid}", "family": None},
                    "source": source,
                },
                "folder": folder,
            }

        cars = [
            # Mixed canonical BMW: FM4 (id 10), FH1 (id 20), FH4 (id 950) -> FH4 wins despite highest ID
            make_car(10, "BMW_FM4", "BMW", "FM4"),
            make_car(20, "BMW_FH1", "BMW", "FH1"),
            make_car(950, "BMW_FH4", "BMW", "FH4"),
            # Mixed canonical SAAB: FM4 (id 11), FH1 (id 30) -> FH1 beats FM4
            make_car(11, "SAAB_FM4", "SAAB", "FM4"),
            make_car(30, "SAAB_FH1", "SAAB", "FH1"),
            # Canonical FM4 (id 50) beats alias FH4 ("POR", id 900)
            make_car(50, "POR_FM4", "PORSCHE", "FM4"),
            make_car(900, "POR_FH4_ALIAS", "POR", "FH4"),
            # Alias FH4 ("VW", id 920) beats alias FM4 ("VW", id 12) when no canonical badge exists
            make_car(12, "VW_FM4_ALIAS", "VW", "FM4"),
            make_car(920, "VW_FH4_ALIAS", "VW", "FH4"),
            # Missing badge.png on FH4 falls back to FH1
            make_car(930, "HON_FH4_NO_BADGE", "HONDA", "FH4", with_badge=False),
            make_car(40, "HON_FH1", "HONDA", "FH1"),
            # Same game + canonical breaks ties by lowest ID
            make_car(960, "FER_FH4_HI", "FERRARI", "FH4"),
            make_car(940, "FER_FH4_LO", "FERRARI", "FH4"),
            # Vanilla maker still mapped in groups without emitting a badge
            make_car(15, "NIS_FM4", "NISSAN", "FM4"),
        ]
        groups, badges = car_gui._maker_groups(cars, self.makes)
        self.assertEqual(groups[10], "BMW")
        self.assertEqual(groups[950], "BMW")
        self.assertEqual(groups[900], "PORSCHE")
        self.assertEqual(groups[920], "VOLKSWAGEN")
        self.assertEqual(groups[15], "NISSAN")
        self.assertNotIn("NISSAN", badges)
        self.assertEqual(badges["BMW"], self.tmp / "950_BMW_FH4" / "badge.png")
        self.assertEqual(badges["SAAB"], self.tmp / "30_SAAB_FH1" / "badge.png")
        self.assertEqual(badges["PORSCHE"], self.tmp / "50_POR_FM4" / "badge.png")
        self.assertEqual(badges["VOLKSWAGEN"], self.tmp / "920_VW_FH4_ALIAS" / "badge.png")
        self.assertEqual(badges["HONDA"], self.tmp / "40_HON_FH1" / "badge.png")
        self.assertEqual(badges["FERRARI"], self.tmp / "940_FER_FH4_LO" / "badge.png")

    def test_hud_lua_and_clear(self):
        game = self.tmp / "game"
        (game / car_gui.GENERATED).mkdir(parents=True)
        car_gui.write_hud_lua(game / car_gui.HUD_LUA, {2: {"ModelName": "ID:700002", "ModelGlyph": 302}})
        text = (game / car_gui.HUD_LUA).read_text()
        self.assertIn('[2] = { ModelName = "ID:700002", ModelGlyph = 302 },', text)
        self.assertEqual(car_gui.generate(game, []), {"cars": 0})  # nothing enabled: no generated files
        self.assertFalse((game / car_gui.GENERATED).exists())
        self.assertFalse((game / car_gui.HUD_LUA).exists())


if __name__ == "__main__":
    unittest.main()


class EmblemTest(unittest.TestCase):
    """Each package's emblem: the most common one goes into the Fonts.fchunk copy, and the cars
    that carry it get GarageEmblem."""

    def setUp(self):
        from dsfforza.build import dsfcar

        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = self.tmp / "game"
        (self.game / "media").mkdir(parents=True)
        (self.game / car_gui.FONTS).write_bytes(b"fonts")
        self.cars = []
        for i, name in enumerate(("XYZ_Car_10", "XYZ_Van_11", "XYZ_Bus_12"), start=7):
            folder = self.tmp / name
            folder.mkdir()
            names = {"maker_group": "XYZ", "model": name.split("_")[1].upper(), "family": None}
            manifest = {"names": names, "source": {"media": name}}
            self.cars.append({"id": i, "key": f"forza.fh1.{name}", "manifest": manifest, "folder": folder})
        self.emblem_file = dsfcar.EMBLEM
        for name, value in (("vanilla_codes", ({}, {})), ("read_strings", {}), ("require_vanilla_stats", None)):
            patcher = mock.patch.object(gui_assets, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def carry(self, index: int, data: bytes) -> None:
        (Path(self.cars[index]["folder"]) / self.emblem_file).write_bytes(data)

    def generate(self, *, font_has_it: bool):
        def add_glyphs(*args):
            args[1].write_bytes(b"copy")  # (fonts, out, glyphs, textures)
            return {}

        with (
            mock.patch.object(car_gui, "font_state", return_value=(set(), font_has_it)),
            mock.patch.object(gui_assets, "add_glyphs", side_effect=add_glyphs) as add,
            mock.patch(
                "dsfforza.build.dsfcar.emblem_problems", side_effect=lambda d: [] if d.startswith(b"DDS") else ["bad"]
            ),
        ):
            report = car_gui.generate(self.game, self.cars, log=lambda _: None)
        hud = (self.game / car_gui.HUD_LUA).read_text()
        shown = [c["id"] for c in self.cars if f"[{c['id']}] = {{" in hud and self._has(hud, c["id"])]
        return report, add, shown

    @staticmethod
    def _has(hud: str, i: int) -> bool:
        line = next(line for line in hud.splitlines() if line.strip().startswith(f"[{i}] = "))
        return "GarageEmblem = 1" in line

    def test_each_package_carries_it(self):
        for i in range(3):
            self.carry(i, b"DDS emblem")
        report, add, shown = self.generate(font_has_it=False)
        self.assertEqual(add.call_args.args[2:], ({}, {gui_assets.FORZA_LOGO_UID: b"DDS emblem"}))  # no glyphs
        self.assertTrue(report["emblem"])
        self.assertEqual(shown, [7, 8, 9])
        redirect = (self.game / car_gui.GENERATED / car_gui.REDIRECT).read_text()
        self.assertIn(r"media\Fonts.fchunk|dsfcars\generated\Fonts.fchunk", redirect)

    def test_a_package_without_one_keeps_the_disc(self):
        self.carry(0, b"DDS emblem")
        self.carry(2, b"not a dds")  # a bad one counts as none
        _, add, shown = self.generate(font_has_it=False)
        self.assertEqual(add.call_args.args[3], {gui_assets.FORZA_LOGO_UID: b"DDS emblem"})
        self.assertEqual(shown, [7])

    def test_the_most_common_emblem_goes_in(self):
        self.carry(0, b"DDS other")
        self.carry(1, b"DDS emblem")
        self.carry(2, b"DDS emblem")
        _, add, shown = self.generate(font_has_it=False)
        self.assertEqual(add.call_args.args[3], {gui_assets.FORZA_LOGO_UID: b"DDS emblem"})
        self.assertEqual(shown, [8, 9])

    def test_a_font_that_has_it_gets_no_second_copy(self):
        self.carry(1, b"DDS emblem")
        report, add, shown = self.generate(font_has_it=True)
        add.assert_not_called()  # no glyphs, nothing to add: the game's font as it is
        self.assertFalse(report["emblem"])
        self.assertEqual(shown, [8])

    def test_no_emblem_no_field(self):
        _, add, shown = self.generate(font_has_it=False)
        add.assert_not_called()
        self.assertEqual(shown, [])


VANILLA_FONTS = Path(__file__).resolve().parents[1] / "out" / "vanilla" / "media" / "Fonts.fchunk"


@unittest.skipUnless(VANILLA_FONTS.exists(), "needs out/vanilla/media/Fonts.fchunk (tools/worktree-setup.ps1)")
class VanillaFontEmblemTest(unittest.TestCase):
    def test_emblem_round_trip(self):
        """add_glyphs with the emblem alone: the copy has it (font_texture reads it back, font_state
        sees it) and the vanilla glyphs are the same; the vanilla font has none."""
        from dsfforza.build import dsfcar

        emblem = gui_assets.picture_dds(gui_assets.forza_emblem_image(gui_assets.maker_badge("FORZA")))
        self.assertEqual(dsfcar.emblem_problems(emblem), [])
        self.assertIsNone(gui_assets.font_texture(VANILLA_FONTS, gui_assets.FORZA_LOGO_UID))
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Fonts.fchunk"
        gui_assets.add_glyphs(VANILLA_FONTS, out, {}, {gui_assets.FORZA_LOGO_UID: emblem})
        self.assertEqual(gui_assets.font_texture(out, gui_assets.FORZA_LOGO_UID), emblem)
        codes, has = car_gui.font_state(out)
        self.assertTrue(has)
        self.assertEqual(codes, car_gui.font_state(VANILLA_FONTS)[0])


class PictureRootLimitTest(unittest.TestCase):
    """The packages' gui.sp gets room for one SPOI per picture (issue #540: pictures sharing a
    SPOI crashed the garage)."""

    def test_generate_passes_the_plugin_limit(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        game = tmp / "game"
        (game / "media").mkdir(parents=True)

        def add_pictures(*args, **_kwargs):
            args[1].write_bytes(b"gui")  # (source, out, pictures)
            return {}

        with (
            mock.patch.object(car_gui, "font_state", return_value=(set(), False)),
            mock.patch.object(car_gui, "plan", return_value=({}, {}, {}, {"dsfforza_x": b"DDS"})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
            mock.patch.object(gui_assets, "add_pictures", side_effect=add_pictures) as add,
        ):
            car_gui.generate(game, [{"id": 1, "key": "k", "manifest": {}, "folder": tmp}], log=lambda _: None)
        self.assertEqual(add.call_args.kwargs["root_limit"], car_gui.GUI_ROOT_LIMIT)


class MissingVehicleStatsTest(unittest.TestCase):
    """Without the decompiled vanilla vehicleStats, generate stops before it writes anything
    (issue #544: every vanilla maker and model was taken for a new one)."""

    def test_generate_refuses(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        game = tmp / "game"
        (game / "media").mkdir(parents=True)
        with (
            mock.patch.object(gui_assets, "VEHICLE_STATS_LUA", tmp / "missing" / "vehiclestats.lua"),
            mock.patch.object(car_gui, "plan") as plan,
            self.assertRaises(SystemExit) as refused,
        ):
            car_gui.generate(game, [{"id": 1, "key": "k", "manifest": {}, "folder": tmp}], log=lambda _: None)
        self.assertIn("game_data prepare", str(refused.exception))
        plan.assert_not_called()
        self.assertFalse((game / car_gui.GENERATED).exists())
        self.assertFalse((game / car_gui.HUD_LUA).exists())


VANILLA_GUI = Path(__file__).resolve().parents[1] / "out" / "vanilla" / "Install" / "gui.sp"


@unittest.skipUnless(VANILLA_GUI.exists(), "needs out/vanilla/Install/gui.sp (tools/worktree-setup.ps1)")
class PictureSpoiTest(unittest.TestCase):
    """add_pictures: one SPOI per picture, DRSP {TEXC, MDID} like each vanilla one; no sharing."""

    def setUp(self):
        from dsfforza.formats import chnk

        with VANILLA_GUI.open("rb") as stream:
            self.vanilla = len(chnk.read_chunk(stream, 0).entries)
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "gui.sp"

    def pictures(self, n):
        return {f"dsfforza_test_{i}": b"DDS " + bytes([i]) * 16 for i in range(n)}

    def test_one_spoi_per_picture(self):
        from dsfforza.formats import chnk
        from dsfforza.formats.vehicle_mesh import child

        pictures = self.pictures(8)
        gui_assets.add_pictures(VANILLA_GUI, self.out, pictures, root_limit=self.vanilla + 8)
        with self.out.open("rb") as stream:
            root = chnk.read_chunk(stream, 0)
            records = gui_assets.read_tables(stream, root)["records"]
            new = [index for _, index, _ in records if index >= self.vanilla]  # appended after the vanilla root
            self.assertEqual(len(new), 8)
            self.assertEqual(len(set(new)), 8)
            for index in new:
                drsp = child(child(root.entries[index], "MDXN"), "DRSP")
                self.assertEqual([c.tag for c in drsp.children], ["TEXC", "MDID"])
            for name, dds in pictures.items():
                self.assertEqual(gui_assets.find_picture(stream, root, name), dds)

    def test_more_than_the_root_holds_is_refused(self):
        with self.assertRaises(ValueError):
            gui_assets.add_pictures(VANILLA_GUI, self.out, self.pictures(9), root_limit=self.vanilla + 8)
        self.assertFalse(self.out.exists())


class RuntimeGuiInjectionTest(unittest.TestCase):
    """Capability-gated runtime injection writes lightweight lists under dsfcars/cars/ instead of
    copying gui.sp, Fonts.fchunk and Locale/*/global.fchunk under dsfcars/generated/."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = self.tmp / "game"
        (self.game / "Install").mkdir(parents=True)
        (self.game / "media").mkdir(parents=True)
        (self.game / "Locale" / "English").mkdir(parents=True)
        (self.game / car_gui.GUI).write_bytes(b"gui")
        (self.game / car_gui.FONTS).write_bytes(b"fonts")
        (self.game / "Locale" / "English" / "global.fchunk").write_bytes(b"loc")
        folder = self.game / "dsfcars" / "cars" / "forza.fh1.LAM_Reventon_08"
        folder.mkdir(parents=True)
        (folder / "picture.dds").write_bytes(b"DDS " + bytes(124))
        (folder / "badge.png").write_bytes(xds.png_bytes(4, 3, bytearray(48)))
        (folder / "plate.png").write_bytes(xds.png_bytes(5, 2, bytearray(40)))
        (folder / "emblem.dds").write_bytes(b"DDS emblem")
        self.cars = [
            {
                "id": 304,
                "key": "forza.fh1.LAM_Reventon_08",
                "manifest": {
                    "names": {"maker_group": "LAMBORGHINI", "model": "REVENT\u00d3N", "family": None},
                    "source": {"media": "LAM_Reventon_08"},
                },
                "folder": folder,
            }
        ]
        for name, value in (("vanilla_codes", ({}, {})), ("read_strings", {}), ("require_vanilla_stats", None)):
            patcher = mock.patch.object(gui_assets, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, caps):
        def fake_copy(*args, **_kwargs):
            args[1].write_bytes(b"copy")
            return {}

        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "add_pictures", side_effect=fake_copy) as add_pic,
            mock.patch.object(gui_assets, "add_glyphs", side_effect=fake_copy) as add_fnt,
            mock.patch.object(gui_assets, "add_strings", side_effect=fake_copy) as add_str,
            mock.patch(
                "dsfforza.build.dsfcar.emblem_problems", side_effect=lambda d: [] if d.startswith(b"DDS") else ["bad"]
            ),
        ):
            report = car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities=caps)
        return report, add_pic, add_fnt, add_str

    def test_all_three_capabilities_skip_generated_and_clean_stale_files(self):
        stale = self.game / car_gui.GENERATED
        stale.mkdir(parents=True)
        (stale / "gui.sp").write_bytes(b"stale")
        (stale / "Fonts.fchunk").write_bytes(b"stale")
        (stale / car_gui.REDIRECT).write_text("Install\\gui.sp|dsfcars\\generated\\gui.sp\n", encoding="utf-8")

        caps = {car_gui.CAP_GUI_PICTURES, car_gui.CAP_LOCALE_STRINGS, car_gui.CAP_HUD_FONTS}
        report, add_pic, add_fnt, add_str = self._run(caps)
        add_pic.assert_not_called()
        add_fnt.assert_not_called()
        add_str.assert_not_called()
        self.assertFalse(stale.exists())
        self.assertEqual(report["redirects"], [])
        self.assertEqual(report["runtime"], ["gui.sp", "strings", "Fonts.fchunk"])

        pics = (self.game / car_gui.PICTURES_LIST).read_text(encoding="utf-8")
        self.assertIn(r"dsfforza_lam_reventon_08 dsfcars\cars\forza.fh1.LAM_Reventon_08\picture.dds", pics)

        strs = (self.game / car_gui.STRINGS_LIST).read_text(encoding="utf-8")
        self.assertIn("700000 LAMBORGHINI", strs)
        self.assertIn("700001 REVENT\u00d3N", strs)
        self.assertIn(f"{gui_assets.GLYPH_STRING_BASE + 256} \\u0100", strs)

        glyphs = (self.game / car_gui.GLYPHS_LIST).read_text(encoding="utf-8")
        self.assertIn(r"glyph 256 badge dsfcars\cars\forza.fh1.LAM_Reventon_08\badge.png", glyphs)
        self.assertIn(r"glyph 257 plate dsfcars\cars\forza.fh1.LAM_Reventon_08\plate.png", glyphs)
        self.assertIn(r"emblem dsfcars\cars\forza.fh1.LAM_Reventon_08\emblem.dds", glyphs)

        # Disabling all cars clears the runtime lists too.
        car_gui.generate(self.game, [], log=lambda _: None, capabilities=caps)
        for rel in (car_gui.PICTURES_LIST, car_gui.STRINGS_LIST, car_gui.GLYPHS_LIST, car_gui.HUD_LUA):
            self.assertFalse((self.game / rel).exists())

    def test_partial_capability_only_skips_gui_sp(self):
        report, add_pic, add_fnt, add_str = self._run({car_gui.CAP_GUI_PICTURES})
        add_pic.assert_not_called()
        add_fnt.assert_called_once()
        add_str.assert_called_once()
        self.assertTrue((self.game / car_gui.PICTURES_LIST).exists())
        self.assertFalse((self.game / car_gui.STRINGS_LIST).exists())
        self.assertFalse((self.game / car_gui.GLYPHS_LIST).exists())
        self.assertFalse((self.game / car_gui.GENERATED / "gui.sp").exists())
        self.assertTrue((self.game / car_gui.GENERATED / "Fonts.fchunk").exists())
        redirect = (self.game / car_gui.GENERATED / car_gui.REDIRECT).read_text(encoding="utf-8")
        self.assertNotIn("gui.sp", redirect)
        self.assertIn("Fonts.fchunk", redirect)
        self.assertEqual(report["runtime"], ["gui.sp"])

    def test_legacy_fallback_removes_stale_runtime_lists(self):
        for rel in (car_gui.PICTURES_LIST, car_gui.STRINGS_LIST, car_gui.GLYPHS_LIST):
            (self.game / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.game / rel).write_text("stale\n", encoding="utf-8")
        _, add_pic, add_fnt, add_str = self._run(set())
        add_pic.assert_called_once()
        add_fnt.assert_called_once()
        add_str.assert_called_once()
        for rel in (car_gui.PICTURES_LIST, car_gui.STRINGS_LIST, car_gui.GLYPHS_LIST):
            self.assertFalse((self.game / rel).exists())
        self.assertTrue((self.game / car_gui.GENERATED / "gui.sp").exists())

    def test_runtime_mode_preserves_traffic_redirect(self):
        from dsfforza.build import traffic

        ai_copy = self.game / traffic.AI_COPY
        ai_copy.parent.mkdir(parents=True, exist_ok=True)
        ai_copy.write_bytes(b"ai")
        caps = {car_gui.CAP_GUI_PICTURES, car_gui.CAP_LOCALE_STRINGS, car_gui.CAP_HUD_FONTS}
        self._run(caps)
        redirect = (self.game / car_gui.GENERATED / car_gui.REDIRECT).read_text(encoding="utf-8")
        self.assertIn(r"media\san_franciscoAI.fchunk|dsfcars\traffic\san_franciscoAI.fchunk", redirect)
        self.assertFalse((self.game / car_gui.GENERATED / "gui.sp").exists())
        self.assertFalse((self.game / car_gui.GENERATED / "Fonts.fchunk").exists())


class MultiEmblemTest(unittest.TestCase):
    """Issue #918: with hud.multi_emblem, distinct per-game emblems get slots 1..12 in one
    emblem atlas (runtime glyphs.txt `emblem` + `emblem_slot N` or legacy packed Fonts.fchunk);
    without the capability, falls back to the majority emblem alone."""

    def setUp(self):
        from dsfforza.build import dsfcar

        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = self.tmp / "game"
        (self.game / "media").mkdir(parents=True)
        (self.game / car_gui.FONTS).write_bytes(b"fonts")

        header = bytearray(128)
        header[:4] = b"DDS "
        header[4:8] = (124).to_bytes(4, "little")
        header[12:16] = (256).to_bytes(4, "little")
        header[16:20] = (512).to_bytes(4, "little")
        header[84:88] = b"DXT5"

        def make_dds(tag: int) -> bytes:
            body = bytearray(128 * 64 * 16)
            bx0, by0, bw, bh = gui_assets.EMBLEM_BLOCK_SRC
            for r in range(bh):
                off = ((by0 + r) * 128 + bx0) * 16
                body[off : off + bw * 16] = bytes([tag]) * (bw * 16)
            return bytes(header) + bytes(body)

        self.emb_fm4 = make_dds(0x11)
        self.emb_fh1 = make_dds(0x22)
        self.cars = []
        specs = [
            (7, "forza.fm4.FER_355_94", "FER_355_94", self.emb_fm4),
            (8, "forza.fm4.FER_F40_87", "FER_F40_87", self.emb_fm4),
            (9, "forza.fh1.FER_250GTO_62", "FER_250GTO_62", self.emb_fh1),
        ]
        for i, key, media, emb in specs:
            folder = self.game / "dsfcars" / "cars" / key
            folder.mkdir(parents=True)
            (folder / dsfcar.EMBLEM).write_bytes(emb)
            manifest = {"names": {"maker_group": "FERRARI", "model": media, "family": None}, "source": {"media": media}}
            self.cars.append({"id": i, "key": key, "manifest": manifest, "folder": folder})
        for name, value in (("vanilla_codes", ({}, {})), ("read_strings", {}), ("require_vanilla_stats", None)):
            patcher = mock.patch.object(gui_assets, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _hud_emblem(self, car_id: int) -> int | None:
        hud = (self.game / car_gui.HUD_LUA).read_text(encoding="utf-8")
        line = next(line for line in hud.splitlines() if line.strip().startswith(f"[{car_id}] = "))
        if "GarageEmblem = " not in line:
            return None
        return int(line.split("GarageEmblem = ", 1)[1].split(",", 1)[0].split("}", 1)[0].strip())

    def test_runtime_multi_emblem_writes_emblem_and_emblem_slot(self):
        caps = {car_gui.CAP_HUD_FONTS, car_gui.CAP_MULTI_EMBLEM}
        with mock.patch.object(car_gui, "font_state", return_value=({65}, False)):
            report = car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities=caps)
        self.assertEqual(report["emblems"], 2)
        # Most common emblem (FM4, 2 cars) takes slot 1; FH1 (1 car) takes slot 2.
        self.assertEqual((self._hud_emblem(7), self._hud_emblem(8), self._hud_emblem(9)), (1, 1, 2))
        glyphs = (self.game / car_gui.GLYPHS_LIST).read_text(encoding="utf-8")
        self.assertIn(r"emblem dsfcars\cars\forza.fm4.FER_355_94\emblem.dds", glyphs)
        self.assertIn(r"emblem_slot 2 dsfcars\cars\forza.fh1.FER_250GTO_62\emblem.dds", glyphs)

    def test_legacy_multi_emblem_packs_atlas(self):
        def fake_add(*args):
            args[1].write_bytes(b"copy")
            return {}

        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "add_glyphs", side_effect=fake_add) as add,
        ):
            report = car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities={car_gui.CAP_MULTI_EMBLEM})
        self.assertEqual(report["emblems"], 2)
        self.assertEqual((self._hud_emblem(7), self._hud_emblem(8), self._hud_emblem(9)), (1, 1, 2))
        packed = add.call_args.args[3][gui_assets.FORZA_LOGO_UID]
        self.assertEqual(packed, gui_assets.pack_emblem_atlas([self.emb_fm4, self.emb_fh1]))

    def test_without_multi_emblem_capability_falls_back_to_majority(self):
        caps = {car_gui.CAP_HUD_FONTS}
        with mock.patch.object(car_gui, "font_state", return_value=({65}, False)):
            report = car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities=caps)
        self.assertEqual(report["emblems"], 1)
        self.assertEqual((self._hud_emblem(7), self._hud_emblem(8), self._hud_emblem(9)), (1, 1, None))
        glyphs = (self.game / car_gui.GLYPHS_LIST).read_text(encoding="utf-8")
        self.assertIn(r"emblem dsfcars\cars\forza.fm4.FER_355_94\emblem.dds", glyphs)
        self.assertFalse(any(line.startswith("emblem_slot ") for line in glyphs.splitlines()))

    def test_hires_tile_emblems_runtime_and_legacy_plugin_compat(self):
        """Issue #928: compact 412x292 tiles are passed directly to hud.hires_emblem plugins and
        downscaled to legacy 512x256 compat files for older plugins lacking hud.hires_emblem."""
        from dsfforza.build import dsfcar

        tile_fm4 = gui_assets.picture_dds(
            gui_assets.forza_emblem_tile(gui_assets.Image(100, 40, fill=(220, 40, 20, 255)))
        )
        tile_fh1 = gui_assets.picture_dds(
            gui_assets.forza_emblem_tile(gui_assets.Image(100, 40, fill=(240, 20, 140, 255)))
        )
        (Path(self.cars[0]["folder"]) / dsfcar.EMBLEM).write_bytes(tile_fm4)
        (Path(self.cars[1]["folder"]) / dsfcar.EMBLEM).write_bytes(tile_fm4)
        (Path(self.cars[2]["folder"]) / dsfcar.EMBLEM).write_bytes(tile_fh1)

        # Older plugin (hud.fonts + hud.multi_emblem, NO hud.hires_emblem): emits 512x256 compat files.
        old_caps = {car_gui.CAP_HUD_FONTS, car_gui.CAP_MULTI_EMBLEM}
        with mock.patch.object(car_gui, "font_state", return_value=({65}, False)):
            car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities=old_caps)
        glyphs_old = (self.game / car_gui.GLYPHS_LIST).read_text(encoding="utf-8")
        self.assertIn(r"emblem dsfcars\cars\emblem_compat_1.dds", glyphs_old)
        self.assertIn(r"emblem_slot 2 dsfcars\cars\emblem_compat_2.dds", glyphs_old)
        c1 = self.game / "dsfcars" / "cars" / "emblem_compat_1.dds"
        self.assertEqual(len(c1.read_bytes()), 128 + 512 * 256)

        # Upgraded plugin (with hud.hires_emblem): points directly at 412x292 tiles and cleans compat files.
        new_caps = {car_gui.CAP_HUD_FONTS, car_gui.CAP_MULTI_EMBLEM, car_gui.CAP_HIRES_EMBLEM}
        with mock.patch.object(car_gui, "font_state", return_value=({65}, False)):
            car_gui.generate(self.game, self.cars, log=lambda _: None, capabilities=new_caps)
        glyphs_new = (self.game / car_gui.GLYPHS_LIST).read_text(encoding="utf-8")
        self.assertIn(r"emblem dsfcars\cars\forza.fm4.FER_355_94\emblem.dds", glyphs_new)
        self.assertIn(r"emblem_slot 2 dsfcars\cars\forza.fh1.FER_250GTO_62\emblem.dds", glyphs_new)
        self.assertFalse(c1.exists())

    def test_car_manager_deduplicates_identical_emblems_via_hardlink(self):
        """Issue #928: Manager._stage hardlinks identical emblem.dds payloads across installed
        cars so 721 cars sharing 2 emblems occupy only 2 files on NTFS."""
        from dsfforza.build import car_manager, dsfcar

        tile = gui_assets.picture_dds(gui_assets.forza_emblem_tile(gui_assets.Image(80, 32, fill=(220, 40, 20, 255))))
        mgr = car_manager.Manager.__new__(car_manager.Manager)
        mgr.cars_dir = self.game / car_manager.CARS_DIR
        mgr.state = {"cars": {}}
        d1 = mgr.cars_dir / "forza.fm4.CAR_A_10"
        d2 = mgr.cars_dir / "forza.fm4.CAR_B_10"
        d1.mkdir(parents=True)
        d2.mkdir(parents=True)
        mgr._stage(d1, {"key": "forza.fm4.CAR_A_10"}, b"sp1", {dsfcar.EMBLEM: tile})
        mgr._stage(d2, {"key": "forza.fm4.CAR_B_10"}, b"sp2", {dsfcar.EMBLEM: tile})
        p1, p2 = d1 / dsfcar.EMBLEM, d2 / dsfcar.EMBLEM
        self.assertEqual(p1.read_bytes(), tile)
        self.assertEqual(p2.read_bytes(), tile)
        self.assertTrue(p1.samefile(p2))
