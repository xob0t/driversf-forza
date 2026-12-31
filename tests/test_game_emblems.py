"""Garage title marks from prepared Xbox artwork and FH4's UI archive (#1321)."""

import io
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from web import worker_py

from dsfforza import REPO
from dsfforza.build import dsfcar, fh4, forza_roster
from dsfforza.formats import xds, xiso
from dsfforza.game import game_data
from dsfforza.game.gui_assets import card


def solid_xds(red: int) -> bytes:
    # A single 32x32 Xbox tile in k_8_8_8_8, big-endian ARGB.
    header = bytearray(xds.HEADER_SIZE)
    struct.pack_into(">II", header, 0x20, 6, 31 | (31 << 13))
    return bytes(header) + bytes((255, red, 0, 0)) * (32 * 32)


class GameEmblems(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(game_data, "REPO", self.root))
        self.gui = self.root / "gui.sp"
        self.gui.touch()
        self.enterContext(patch.object(card.chnk, "read_chunk"))
        self.enterContext(patch.object(card, "find_picture", return_value=None))

    def test_prepare_and_pack_without_discs(self):
        self.enterContext(patch.object(game_data, "vehiclestats_text", return_value="stats"))
        discs = {"FH1": self.root / "a.iso", "FM4": self.root / "b.iso"}
        marks = {"FH1": solid_xds(100), "FM4": solid_xds(200)}
        archives = {
            "media/ui/textures/Horizon.zip": ("e3/e3largelogo.xds", marks["FH1"]),
            "Media/UI/Textures.zip": ("UI4/Logos/Forza/FM4_Logo.xds", marks["FM4"]),
        }
        for game in marks:
            db = self.root / "out/cache" / game.lower() / "gamedb.slt"
            db.parent.mkdir(parents=True)
            db.touch()

        def open_archive(name):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr(*archives[name])
            return stream

        with (
            patch.object(forza_roster, "game_discs", return_value=discs),
            patch.object(xiso, "XIso") as iso,
        ):
            iso.return_value.find.side_effect = lambda name: name
            iso.return_value.open.side_effect = open_archive
            game_data.prepare(self.root, list(discs.values()), log=Mock())

        with patch.object(xiso, "XIso", side_effect=AssertionError("unexpected disc read")):
            done = game_data.prepare(self.root, [], log=Mock(), force=True)
            worker = worker_py._RenderAssetsCache()
            for game, data in marks.items():
                path = done[f"emblem {game}"]
                self.assertEqual(path.read_bytes(), data)
                tile = card.emblem_texture([], self.gui, game)
                self.assertEqual(dsfcar.emblem_problems(tile), [])
                self.assertEqual(len(tile), card.EMBLEM_TILE_DXT5_SIZE)
                web_tile = worker.get_emblem(card.ForzaUI(), (), None, None, game=game)
                self.assertEqual(dsfcar.dds_info(web_tile), (412, 292, b"DXT5", 0))
                self.assertEqual(web_tile, tile)
                self.assertEqual(card.forza_emblem_logo(card.ForzaUI(), game).px[0], data[xds.HEADER_SIZE + 1])
                # Replacing or removing the XDS must invalidate even a warm DDS cache.
                replacement = path.with_suffix(".tmp")
                replacement.write_bytes(solid_xds(255))
                replacement.replace(path)
                self.assertNotEqual(card.emblem_texture([], self.gui, game), tile)
                path.unlink()
                with self.assertRaisesRegex(ValueError, rf"{game}.*game_data prepare.*{game.lower()}_emblem.xds"):
                    card.emblem_texture([], self.gui, game)
            messages = []
            game_data.prepare(self.root, [], log=messages.append)
            for game in marks:
                self.assertTrue(any(f"warning: cache-only {game}" in line for line in messages))

    def test_fh4_encodes_the_native_tile(self):
        archive = self.root / "ui/textures/data_bound/Anthem.zip"
        archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Icons/Anthem-Logo-Vert.swatchbin", b"stub")
        logo = Image.new("RGBA", (80, 60), (255, 30, 180, 255))
        stream = io.BytesIO()
        logo.save(stream, format="PNG")
        texture = Mock(buffer=stream.getvalue())
        with (
            patch.object(fh4, "reader", return_value={"Texture": Mock(return_value=texture)}),
            patch.object(fh4, "template", return_value=None),
        ):
            tile = fh4.emblem(self.root / "cars")
            web_tile = worker_py._RenderAssetsCache().get_fh4_emblem(self.root / "cars", None, None)
        self.assertEqual(dsfcar.dds_info(web_tile), (412, 292, b"DXT5", 0))
        self.assertEqual(web_tile, tile)
        self.assertEqual(dsfcar.emblem_problems(tile), [])
        self.assertEqual(len(tile), card.EMBLEM_TILE_DXT5_SIZE)
        self.assertEqual(tile, card.picture_dds(card.forza_emblem_tile(card.Image(*logo.size, logo.tobytes()))))

    def _prepare_synthetic_xbox_logos(self) -> Path:
        from dsfforza.build import fm4_dlc

        self.enterContext(patch.object(game_data, "vehiclestats_text", return_value="stats"))
        discs = {"FH1": self.root / "fh1.iso", "FM4": self.root / "fm4.iso"}
        fh1_entries = {
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_Ford_Logo.xds": solid_xds(10),
            "UI4/Logos/Manufacturer_Logos/L_MAN_Saab_Logo.xds": solid_xds(15),
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_Mercedes_Logo.xds": solid_xds(40),
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_AUS_Logo.xds": solid_xds(50),
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_DISC_Logo.xds": solid_xds(55),
            "UI4/Logos/Manufacturer_Logos_kinect/L_MAN_Ford_Logo.xds": solid_xds(99),
        }
        fm4_entries = {
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_Ford_Logo.xds": solid_xds(20),
            "UI4/Logos/Manufacturer_Logos_LG/L_MAN_Saab_Logo.xds": solid_xds(25),
            "UI4/Logos/Manufacturer_Logos/L_MAN_Renault_Logo.xds": solid_xds(30),
            "UI4/Logos/Forza/FM4_Logo.xds": solid_xds(88),
        }
        dlc_payloads = {
            "ui4/logos/manufacturer_logos_lg/l_man_aus_logo.xds": solid_xds(60),
            "ui4/logos/manufacturer_logos/l_man_nob_logo.xds": solid_xds(70),
        }

        class FakePackUI:
            def __init__(self):
                self.keys = {"austin-healey": "AUS", "noble": "NOB", "onlydisc": "DISC"}
                self.files = {k: ("p", "z", k) for k in dlc_payloads}

            @staticmethod
            def read(name: str) -> bytes | None:
                return dlc_payloads.get(name.lower())

        def open_archive(name):
            stream = io.BytesIO()
            members = {
                "media/ui/Textures.zip": fh1_entries,
                "Media/UI/Textures.zip": fm4_entries,
                "media/ui/textures/Horizon.zip": {"E3/E3LargeLogo.xds": solid_xds(77)},
            }[name]
            with zipfile.ZipFile(stream, "w") as zf:
                for k, v in members.items():
                    zf.writestr(k, v)
            return stream

        with (
            patch.object(forza_roster, "game_discs", return_value=discs),
            patch.object(fm4_dlc, "packages", return_value=[object()]),
            patch.object(fm4_dlc.PackUI, "cached", return_value=FakePackUI()),
            patch.object(xiso, "XIso") as iso,
        ):
            iso.return_value.find.side_effect = lambda name: name
            iso.return_value.open.side_effect = open_archive
            done = game_data.prepare(self.root, list(discs.values()), log=Mock())
        return done["xbox logos"]

    def test_prepare_and_read_xbox_logos_without_discs(self):
        """game_data.prepare caches per-tier Xbox logos (fh1/, fm4/, dlc/) + dlc_keys.json, and
        ForzaUI(None, None, []) enforces tier precedence, strict DLC lookup, DSFF_FM4_DLC=0, and
        stat-key cache invalidation."""
        import os

        from dsfforza.build import fm4_dlc
        from dsfforza.game.gui_assets import sources

        cache_zip = self._prepare_synthetic_xbox_logos()
        self.assertEqual(cache_zip, game_data.xbox_logos_cache_path())
        with zipfile.ZipFile(cache_zip) as zf:
            names = set(zf.namelist())
        self.assertNotIn("fh1/ui4/logos/manufacturer_logos_kinect/l_man_ford_logo.xds", names)
        self.assertIn("fh1/ui4/logos/manufacturer_logos/l_man_saab_logo.xds", names)
        self.assertIn("fm4/ui4/logos/manufacturer_logos_lg/l_man_saab_logo.xds", names)
        self.assertIn("dlc/ui4/logos/manufacturer_logos_lg/l_man_aus_logo.xds", names)
        self.assertIn(game_data.XBOX_LOGO_DLC_KEYS, names)

        sources._LOGO_IMAGE_CACHE.clear()
        with (
            patch.object(xiso, "XIso", side_effect=AssertionError("unexpected disc read")),
            patch.object(fm4_dlc, "packages", return_value=[]),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop(fm4_dlc.ENV, None)
            ui = sources.ForzaUI(None, None, [])
            try:
                self.assertEqual(sources.logo_image(ui, "Ford").px[0], 10)  # FH1 beats FM4
                self.assertEqual(sources.logo_image(ui, "Saab").px[0], 15)  # FH1 non-LG beats FM4 LG
                self.assertEqual(sources.logo_image(ui, "Renault").px[0], 30)  # FM4-only logo
                self.assertEqual(sources.logo_image(ui, "Mercedes-Benz").px[0], 40)  # LOGO_ALIASES
                self.assertEqual(sources.logo_image(ui, "Austin-Healey").px[0], 60)  # DLC key stays in dlc/
                self.assertEqual(sources.logo_image(ui, "Noble").px[0], 70)  # DLC-only logo
                self.assertIsNone(sources.logo_image(ui, "OnlyDisc"))  # DLC key must not match fh1/
                self.assertIsNone(sources.logo_image(ui, "UnknownMaker"))
                hit, cached_img = sources.cached_logo_image([], "Renault")
                self.assertTrue(hit)
                self.assertEqual(cached_img.px[0], 30)
            finally:
                ui.close()
                self.assertIsNone(ui._logo_cache)

            # Disabling FM4 DLC skips dlc/ tier and invalidates _LOGO_IMAGE_CACHE.
            os.environ[fm4_dlc.ENV] = "0"
            self.assertFalse(sources.cached_logo_image([], "Noble")[0])
            ui_nodlc = sources.ForzaUI(None, None, [])
            try:
                self.assertIsNone(sources.logo_image(ui_nodlc, "Austin-Healey"))
                self.assertIsNone(sources.logo_image(ui_nodlc, "Noble"))
                self.assertEqual(sources.logo_image(ui_nodlc, "Renault").px[0], 30)
            finally:
                ui_nodlc.close()

            # Replacing xbox_logos.zip invalidates _LOGO_IMAGE_CACHE; deleting returns None cleanly.
            game_data._write_xbox_logos_zip(
                cache_zip,
                {"fm4/ui4/logos/manufacturer_logos/l_man_renault_logo.xds": solid_xds(211)},
                {},
            )
            self.assertFalse(sources.cached_logo_image([], "Renault")[0])
            ui2 = sources.ForzaUI(None, None, [])
            try:
                self.assertEqual(sources.logo_image(ui2, "Renault").px[0], 211)
            finally:
                ui2.close()

            cache_zip.unlink()
            ui3 = sources.ForzaUI(None, None, [])
            try:
                self.assertIsNone(ui3.logo("Renault"))
                self.assertIsNone(sources.logo_image(ui3, "Renault"))
            finally:
                ui3.close()

    def test_xbox_logos_corrupt_members_close_safety_and_discless_prepare(self):
        """Corrupt cached XDS members degrade to None, bad dlc_keys.json closes its ZipFile,
        ForzaUI.close() closes every handle despite exceptions, and prepare(game, []) never
        writes or overwrites xbox_logos.zip with a DLC-only archive."""
        from dsfforza.build import fm4_dlc
        from dsfforza.game.gui_assets import sources

        self.enterContext(patch.object(game_data, "vehiclestats_text", return_value="stats"))
        cache_zip = game_data.xbox_logos_cache_path()

        # prepare(game, []) must not write a DLC-only xbox_logos.zip even when packs exist.
        with (
            patch.object(fm4_dlc, "packages", return_value=[object()]),
            patch.object(fm4_dlc.PackUI, "cached", side_effect=AssertionError("must not read packs without discs")),
        ):
            done = game_data.prepare(self.root, [], log=Mock(), force=True)
        self.assertNotIn("xbox logos", done)
        self.assertFalse(cache_zip.exists())

        # Corrupt FH1 XDS degrades cleanly to FM4 fallback; wholly corrupt member returns None.
        game_data._write_xbox_logos_zip(
            cache_zip,
            {
                "fh1/ui4/logos/manufacturer_logos_lg/l_man_ford_logo.xds": b"truncated",
                "fm4/ui4/logos/manufacturer_logos_lg/l_man_ford_logo.xds": solid_xds(123),
                "fh1/ui4/logos/manufacturer_logos_lg/l_man_broken_logo.xds": b"bad-xds",
            },
            {},
        )
        ui = sources.ForzaUI(None, None, [])
        try:
            self.assertEqual(ui.logo("Ford")[2][0], 123)
            self.assertIsNone(ui.logo("Broken"))
        finally:
            ui.close()

        # Corrupt dlc_keys.json closes the ZipFile and marks _logo_cache False.
        with zipfile.ZipFile(cache_zip, "w") as zf:
            zf.writestr(game_data.XBOX_LOGO_DLC_KEYS, b"{not json")
        ui_bad = sources.ForzaUI(None, None, [])
        self.assertIsNone(ui_bad.logo("Ford"))
        self.assertIs(ui_bad._logo_cache, False)
        cache_zip.unlink()  # succeeds on Windows only if the ZipFile handle was closed

        # ForzaUI.close() closes fallback and logo_cache even when image.close() raises.
        img_handle = Mock()
        img_handle.close.side_effect = OSError("boom")
        fb_handle, zip_handle = Mock(), Mock()
        ui_close = sources.ForzaUI(None, None, [])
        ui_close.image = img_handle
        ui_close.fallback = (fb_handle, None, {})
        ui_close._logo_cache = (zip_handle, {}, {})
        with self.assertRaises(OSError):
            ui_close.close()
        fb_handle.close.assert_called_once()
        zip_handle.close.assert_called_once()
        self.assertIsNone(ui_close.image)
        self.assertIsNone(ui_close.fallback)
        self.assertIsNone(ui_close._logo_cache)
        ui_close.close()  # repeated close is a no-op

    @unittest.skipUnless(shutil.which("powershell.exe"), "requires Windows PowerShell")
    def test_worktree_seeds_missing_emblems_before_prepare(self):
        main = self.root / "main/out/db"
        local = self.root / "worker/out/db"
        tools = self.root / "worker/tools"
        main.mkdir(parents=True)
        tools.mkdir(parents=True)
        shutil.copy(REPO / "tools/worktree-setup.ps1", tools)
        (main / "unrelated.xds").write_bytes(b"other")
        (main / "fm4_emblem.xds").write_bytes(solid_xds(100))

        def setup():
            # Run the complete script against a synthetic worktree list, without discs or uv.
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    r'function git { "worktree $PWD\main" }; $env:PATH = ""; & .\worker\tools\worktree-setup.ps1',
                ],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("uv not found", result.stdout)

        setup()
        self.assertEqual(list(local.iterdir()), [local / "fm4_emblem.xds"])
        self.assertEqual((local / "fm4_emblem.xds").read_bytes(), solid_xds(100))
        (local / "fm4_emblem.xds").write_bytes(solid_xds(150))
        (main / "fh1_emblem.xds").write_bytes(solid_xds(200))
        setup()
        self.assertEqual((main / "fm4_emblem.xds").read_bytes(), solid_xds(100))
        self.assertEqual((local / "fm4_emblem.xds").read_bytes(), solid_xds(150))
        self.assertEqual((local / "fh1_emblem.xds").read_bytes(), solid_xds(200))
