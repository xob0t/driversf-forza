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
