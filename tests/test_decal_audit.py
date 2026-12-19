"""Offline unit tests for `dsfforza.harness.decal_audit` (Stage 1 FORZA_Decal audit)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from dsfforza import cli
from dsfforza.formats import carbin
from dsfforza.game import car_render as cr
from dsfforza.harness import decal_audit as da


class _FakeSub:
    def __init__(self, tris: list[tuple[int, int, int]]) -> None:
        self._tris = tris
        self.uv_transform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)

    def triangles(self) -> list[tuple[int, int, int]]:
        return self._tris


class _FakeSec:
    def __init__(self, pool: list[carbin.Vertex]) -> None:
        self._pool = pool

    def vertices_for(self, _sub) -> list[carbin.Vertex]:
        return self._pool


class DecalAuditTests(unittest.TestCase):
    def test_cli_registered_and_parser(self) -> None:
        self.assertEqual(cli.TOOLS.get("decal_audit"), "dsfforza.harness.decal_audit")
        parser = da.build_parser()
        args = parser.parse_args(["survey", "--jobs", "2", "--cars", "NIS_370Z_10"])
        self.assertEqual(args.cmd, "survey")
        self.assertEqual(args.jobs, 2)
        self.assertEqual(args.cars, "NIS_370Z_10")

        sargs = parser.parse_args(["sheet", "out/audit", "--build", "out/build", "--top", "12"])
        self.assertEqual(sargs.cmd, "sheet")
        self.assertEqual(sargs.top, 12)

    def test_discover_cache_cars_skips_non_carbin_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fh1" / "NIS_370Z_10").mkdir(parents=True)
            (root / "fh1" / "NIS_370Z_10" / "NIS_370Z_10.carbin").write_bytes(b"")
            (root / "fh1" / "strings").mkdir(parents=True)
            (root / "fm4" / "ACU_15_ARX01b_08").mkdir(parents=True)
            (root / "fm4" / "ACU_15_ARX01b_08" / "ACU_15_ARX01b_08.carbin").write_bytes(b"")
            (root / "fm4" / "dlc-1234").mkdir(parents=True)

            found = da.discover_cache_cars(root)
            self.assertEqual(
                [(g, m) for g, m, _ in found],
                [("FH1", "NIS_370Z_10"), ("FM4", "ACU_15_ARX01b_08")],
            )

    def test_alpha_technique_classifier(self) -> None:
        for yes in (
            "badge",
            "badge2",
            "emblem",
            "stripe_badge",
            "cockpit_badge",
            "brake_badge",
            "wheel_emblem",
            "wheel_emblem_V2",
            "grille1_alpha",
            "grille2_alpha",
            "bump_stitching",
            "defrost_lines",
        ):
            self.assertTrue(da._is_alpha_tech(yes), yes)
        for no in ("body", "body_2", "misc", "grille1", "grille2", "chrome", "window"):
            self.assertFalse(da._is_alpha_tech(no), no)

    def test_score_and_aggregate_dedup_and_modl_cap(self) -> None:
        rec_fh1 = {
            "game": "FH1",
            "media": "CAR_A",
            "alpha": {
                "badge": {
                    "subs": 4,
                    "orig_tris": 100,
                    "dropped_tris": 5,
                    "mixed_tris": 90,
                    "opaque_tris": 5,
                    "px_total": 10000,
                    "px_opaque": 4000,
                    "px_soft": 2500,
                    "badge_scale_bug_tris": 100,
                    "emblem_metallic_bug_tris": 0,
                }
            },
            "paint": {
                "emblem": {
                    "subs": 2,
                    "orig_tris": 80,
                    "mixed_tris": 60,
                    "opaque_tris": 10,
                    "paint_only_tris": 10,
                    "trim_art_dropped_tris": 20,
                    "px_total": 8000,
                    "px_opaque": 3000,
                    "px_paint": 5000,
                    "px_soft": 1200,
                    "lost_live_paint_tris": 70,
                }
            },
            "cutout_lod1": {
                "elapsed_ms": 120.5,
                "by_tech": {"badge": {"cut": 90, "made": 2700, "fallback": 1, "area": 0.02}},
            },
            "native_atlases": {"nodamage": [1024, 1024], "nodamage_lod0": [2048, 2048]},
            "nodamage_uv_px": 900000,
            "est_512_scale": 0.5396,
            "ext_alpha_techs": ["badge", "emblem", "stripe_badge"],
            "ext_alpha_part_techs": 10,
            "build": {
                "built_cutout": {"body/badge": {"cut": 180, "made": 5400, "fallback": 1, "area": 0.04}},
                "interior_atlas": {"w": 512, "h": 512, "nodamage_regions": 12, "nodamage_scale": 0.25},
                "modl": {"ext_max_t": 14, "full_max_t": 9},
            },
        }
        rec_fm4_dup = {**rec_fh1, "game": "FM4"}
        rec_err = {"game": "FM4", "media": "CAR_BAD", "error": "ValueError: corrupt"}

        summary = da.aggregate_survey([rec_fm4_dup, rec_fh1, rec_err])
        self.assertEqual(summary["total_cached_cars"], 3)
        self.assertEqual(summary["ok_cached_cars"], 2)
        self.assertEqual(summary["unique_media"], 1)
        self.assertEqual(len(summary["errors"]), 1)
        # FH1 wins dedup over FM4
        self.assertEqual(summary["ranked_cars"][0]["game"], "FH1")
        tags = summary["ranked_cars"][0]["tags"]
        self.assertIn("cutout_explosion", tags)
        self.assertIn("cutout_fallback", tags)
        self.assertIn("badge_paintscale_0.5", tags)
        self.assertIn("lost_live_paint", tags)
        self.assertIn("atlas_blur", tags)

        # MODL headroom: ext_max_t=14 + 3 techs = 17 >= 16 -> 1 overflow transparent, 0 opaque+clip
        mh = summary["modl_headroom"]
        self.assertEqual(mh["current_max_t_ext"], 14)
        self.assertEqual(mh["overflow_cars_transparent_per_tech"], 1)
        self.assertEqual(mh["overflow_cars_transparent_per_part"], 1)
        self.assertEqual(mh["overflow_cars_opaque_clip"], 0)

    def test_decoded_oracle_patch_and_contact_sheet_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            mat_badge = cr.Material("textured", None, np.ones(3, np.float32), name="badge", scale=1.0)
            mat_emblem = cr.Material("textured", None, np.ones(3, np.float32), name="emblem", scale=1.0)
            mat_body = cr.Material("textured", None, np.ones(3, np.float32), name="body", scale=1.0)
            scene = cr.Scene(
                pos=np.zeros((0, 3, 3), np.float32),
                nrm=np.zeros((0, 3, 3), np.float32),
                uv=np.zeros((0, 3, 2), np.float32),
                ao=np.zeros((0, 3), np.float32),
                mat=np.zeros(0, np.int32),
                materials=[mat_badge, mat_emblem, mat_body],
            )
            patched = da._apply_decoded_decal_oracle(scene, folder)
            self.assertAlmostEqual(patched.materials[0].scale, 0.5)
            self.assertAlmostEqual(patched.materials[1].scale, 0.13)
            self.assertAlmostEqual(patched.materials[2].scale, 1.0)

            # Synthetic contact sheet stays well under 500 KB
            img_a = np.full((160, 280, 3), 120, dtype=np.uint8)
            img_b = np.full((160, 280, 3), 200, dtype=np.uint8)
            items = [
                {
                    "media": f"CAR_{i:02d}",
                    "game": "FH1",
                    "view": "rear",
                    "techs": ["badge", "emblem"],
                    "mean_de": 22.5,
                    "cut_in": 40,
                    "cut_made": 1200,
                    "crop_ref": img_a,
                    "crop_ours": img_b,
                }
                for i in range(16)
            ]
            jpg = folder / "sheet.jpg"
            size = da._compose_contact_sheet(items, jpg)
            self.assertTrue(jpg.is_file())
            self.assertGreater(size, 1000)
            self.assertLess(size, 500_000)

    def test_sample_sub_alpha_triangle_count_invariant(self) -> None:
        # 8x8 RGBA atlas: left half transparent (a=0), right half opaque (a=255)
        rgba = bytearray(8 * 8 * 4)
        for y in range(8):
            for x in range(4, 8):
                rgba[(y * 8 + x) * 4 + 3] = 255
        atlas = (8, 8, rgba)

        def _v(u: float, v: float) -> carbin.Vertex:
            return carbin.Vertex(position=(0.0, 0.0, 0.0), normal=(0.0, 1.0, 0.0), uv0=(u, v), uv1=(0.0, 0.0))

        # 3 triangles: one transparent (dropped), one straddling (mixed), one opaque
        pool = [
            _v(0.05, 0.1),
            _v(0.4, 0.1),
            _v(0.2, 0.9),
            _v(0.1, 0.1),
            _v(0.9, 0.1),
            _v(0.5, 0.9),
            _v(0.55, 0.1),
            _v(0.95, 0.1),
            _v(0.75, 0.9),
        ]
        sub = _FakeSub([(0, 1, 2), (3, 4, 5), (6, 7, 8)])
        sec = _FakeSec(pool)
        st = da._sample_sub_alpha(sec, sub, atlas)
        self.assertEqual(st["tris"], 3)
        self.assertEqual(st["dropped_tris"], 1)
        self.assertEqual(st["mixed_tris"], 1)
        self.assertEqual(st["opaque_tris"], 1)
        self.assertEqual(st["dropped_tris"] + st["mixed_tris"] + st["opaque_tris"], st["tris"])


if __name__ == "__main__":
    unittest.main()
