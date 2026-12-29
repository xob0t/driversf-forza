"""Multi-base Xbox factory texture wiring, packing, sharing and validation (#1209 Phase 3)."""

from __future__ import annotations

import io
import sqlite3
import struct
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from tests.test_decals import _template
from tests.test_lamp_shaders import _container, _leaf

from dsfforza.build import dsfcar
from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import decals, paint, trims
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert.cockpit.body_art import plan_cockpit_decals
from dsfforza.formats import carbin, chnk, dds, upvh
from dsfforza.formats.chnk import child, leaf_bytes


def _make_xds(rgba: np.ndarray) -> bytes:
    """Encode an (H, W, 4) uint8 RGBA image into a minimal untile-able DXT5 Xbox XDS blob."""
    h, w = rgba.shape[:2]
    dds_blob = dds.dds_file(rgba, w, h, mips=1, fourcc=b"DXT5")
    blocks = dds_blob[128 : 128 + w * h]
    # Build a valid XDS header (untile reads linear DXT5 blocks when tiled flag is 0).
    hdr = bytearray(0x6C)
    hdr[0:4] = b"XDS\0"
    # Minimal XDS matching xds.untile? Check xds format below via xds.untile monkeypatch if needed.
    return bytes(hdr) + blocks


def _make_tri_section(name: str, tech: str, uvs, *, lod: int = 1) -> carbin.Section:
    zero = (0.0, 0.0, 0.0)
    verts = [carbin.Vertex(zero, uv, (0.0, 0.0), (0.0, 1.0, 0.0)) for uv in uvs]
    tris = list(range(len(uvs)))
    sub = carbin.SubSection(tech, lod, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0), tris)
    return carbin.Section(name, zero, zero, zero, verts, verts, [sub])


def _dummy_drsp():
    texc = _container("TEXC", [_leaf("UIDC", bytes(8)), _leaf("DXTC", dds.dds_file(bytes(64), 4, 4))])
    return _container("DRSP", [texc])


def _dummy_vehc():
    return _container("VEHC", [_container("MDXN", [_dummy_drsp()])])


def _binding(template):
    installed = dm.Installed(texture=bytes(8), materials={}, layout={})
    return dm.Binding(texturing=None, installed=installed, _lights_template=template)


def _marp_dict(maco) -> dict[int, tuple[bytes, dict[str, bytes]]]:
    out = {}
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        mh = leaf_bytes(None, child(marc, "MARH"))
        pass_id = struct.unpack_from("<I", mh, 0)[0]
        gpch = mh[16:24]
        params = {}
        for p in marc.children:
            if p.tag == "MARP":
                raw = leaf_bytes(None, p)
                pname = raw[:32].split(b"\0", 1)[0].decode("latin-1")
                params[pname] = raw[32:48]
        out[pass_id] = (gpch, params)
    return out


class MultiBasePaletteTests(unittest.TestCase):
    @staticmethod
    def _make_db(path: Path, car_rows, color_rows, stripe_rows=()) -> None:
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE Data_Car(Id, MediaName, HasRaceLivery);
                CREATE TABLE List_ColorClass(ColorClassId, ColorClass);
                CREATE TABLE Combo_Colors(Ordinal, Sequence, RGB, Metallic, ColorClassId, BaseTexture);
                CREATE TABLE StripeColors(Ordinal, Sequence, ColorStripe);
            """)
            db.executemany("INSERT INTO Data_Car VALUES(?, ?, ?)", car_rows)
            db.executemany("INSERT INTO Combo_Colors VALUES(?, ?, ?, ?, NULL, ?)", color_rows)
            db.executemany("INSERT INTO StripeColors VALUES(?, ?, ?)", stripe_rows)
            db.commit()

    def test_multi_base_palette_selector_restores_stripes_and_shader_settings(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "gamedb.slt"
            self._make_db(
                db,
                [(1, "SHELBY", 0)],
                [
                    (1, 1, 0x0085D4, 0, "nodamagewhitestripe.tga"),
                    (1, 2, 0x0085D4, 0, "nodamageblackstripe.tga"),
                    (1, 3, 0x0085D4, 0, "nodamage.tga"),
                    (1, 4, 0x920024, 1, "nodamagewhitestripe.tga"),
                    (1, 5, 0x920024, 1, "nodamageredstripe.tga"),
                ],
                stripe_rows=[(1, 1, 0xFFFFFF), (1, 2, 0x101010), (1, 5, 0xCC0000)],
            )
            bt = folder / "base_textures"
            bt.mkdir()
            for stem in ("nodamagewhitestripe", "nodamageblackstripe", "nodamage", "nodamageredstripe"):
                (bt / f"{stem}.xds").write_bytes(b"stub")
            (folder / "ColorShaderSettings2.xml").write_text('<body><FresnelScalar value="0.45"/></body>')

            colours = paint.forza_colours(db, "SHELBY", folder)
            picked = paint.pick_colours(colours)
            self.assertEqual([c.sequence for c in picked], [1, 2, 3, 4, 5])
            self.assertTrue(all(c.atlas_matches for c in picked))
            self.assertEqual([c.base_index for c in picked], [0, 1, 2, 0, 3])
            self.assertEqual(
                paint.active_base_textures(picked),
                ["nodamagewhitestripe.tga", "nodamageblackstripe.tga", "nodamage.tga", "nodamageredstripe.tga"],
            )
            self.assertEqual(picked[0].stripe, (255, 255, 255))
            self.assertEqual(picked[1].stripe, (16, 16, 16))
            self.assertIsNone(picked[2].stripe)
            self.assertEqual(picked[4].stripe, (204, 0, 0))
            self.assertEqual(picked[1].body, {"FresnelScalar": 0.45})

            for c in picked:
                params = paint.shade(c)
                self.assertEqual(params["g_vec3TintColour2"][3], 1.0)
                self.assertEqual(params["g_vec3TintColour3"][3], 1.0 + c.base_index)

    def test_sixteen_choice_cap_limits_active_bases_and_single_base_fallback(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "gamedb.slt"
            # Car A (599GTO style): 5 bases total, 5th first appears at finish 17 -> only 4 active.
            rows_a = [(1, i, 0x100000 + i, 0, f"nodamage_{i % 4}.tga") for i in range(1, 17)]
            rows_a.append((1, 17, 0x200000, 0, "nodamage_late.tga"))
            # Car B (ChargerRT_69 style): 3 bases total, finishes 1..16 all use sheet 0 -> stays single-base.
            rows_b = [(2, i, 0x300000 + i, 0, "nodamage.tga") for i in range(1, 17)]
            rows_b.extend([(2, 17, 0x400001, 0, "nodamage_nostripe.tga"), (2, 18, 0x400002, 0, "nodamage_white.tga")])
            self._make_db(db, [(1, "GTO", 0), (2, "CHARGER", 0)], rows_a + rows_b)
            bt = folder / "base_textures"
            bt.mkdir()
            for stem in (
                "nodamage_0",
                "nodamage_1",
                "nodamage_2",
                "nodamage_3",
                "nodamage_late",
                "nodamage",
                "nodamage_nostripe",
                "nodamage_white",
            ):
                (bt / f"{stem}.xds").write_bytes(b"stub")

            picked_a = paint.pick_colours(paint.forza_colours(db, "GTO", folder))
            self.assertEqual(len(picked_a), 16)
            self.assertEqual(
                paint.active_base_textures(picked_a),
                ["nodamage_1.tga", "nodamage_2.tga", "nodamage_3.tga", "nodamage_0.tga"],
            )
            self.assertEqual([c.base_index for c in picked_a[:4]], [0, 1, 2, 3])

            picked_b = paint.pick_colours(paint.forza_colours(db, "CHARGER", folder))
            self.assertEqual(len(picked_b), 16)
            self.assertEqual(paint.active_base_textures(picked_b), [])
            self.assertTrue(all(c.base_index == 0 for c in picked_b))
            self.assertTrue(all(paint.shade(c)["g_vec3TintColour3"][3] == 1.0 for c in picked_b))

    def test_has_race_livery_multi_base_requires_extracted_variants_and_skips_stripes(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "gamedb.slt"
            self._make_db(
                db,
                [(1397, "KOE_Agera_11", 1)],
                [
                    (1397, 1, 0x616264, 1, "nodamage_darkgrey.tga"),
                    (1397, 2, 0xEF0506, 0, "nodamage_red.tga"),
                    (1397, 7, 0xD8D8D8, 0, "nodamage.tga"),
                ],
                stripe_rows=[(1397, 1, 0x0055FF), (1397, 2, 0xFF0000)],
            )
            # Without folder or with only one sheet on disk: False.
            self.assertFalse(fm.has_factory_livery(db, "KOE_Agera_11"))
            (folder / "nodamage.xds").write_bytes(b"only-one")
            self.assertFalse(fm.has_factory_livery(db, "KOE_Agera_11", folder=folder))
            # Once multi-base sheets exist in base_textures/: True, and stripes stay None.
            bt = folder / "base_textures"
            bt.mkdir()
            for stem in ("nodamage_darkgrey", "nodamage_red", "nodamage"):
                (bt / f"{stem}.xds").write_bytes(b"sheet")
            self.assertTrue(fm.has_factory_livery(db, "KOE_Agera_11", folder=folder))
            picked = paint.pick_colours(paint.forza_colours(db, "KOE_Agera_11", folder))
            self.assertEqual([c.base_index for c in picked], [0, 1, 2])
            self.assertTrue(all(c.has_race_livery and c.stripe is None for c in picked))

    def test_resolve_base_paths_falls_back_to_plain_lod0_on_missing_variant(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            bt = folder / "base_textures"
            bt.mkdir()
            plain_main = bt / "nodamage.xds"
            silver_main = bt / "nodamage_silvertrim.xds"
            plain_lod0 = bt / "nodamage_lod0.xds"
            for p, data in ((plain_main, b"m0"), (silver_main, b"m1"), (plain_lod0, b"l0")):
                p.write_bytes(data)
            self.assertEqual(
                fm.resolve_base_paths(folder, ["nodamage.tga", "nodamage_silvertrim.tga"], lod0=False),
                [plain_main, silver_main],
            )
            self.assertEqual(
                fm.resolve_base_paths(folder, ["nodamage.tga", "nodamage_silvertrim.tga"], lod0=True),
                [plain_lod0, plain_lod0],
            )

    def test_cache_only_loose_root_sheet_retained_under_selected_base_override(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "gamedb.slt"
            self._make_db(
                db,
                [(1397, "KOE_Agera_11", 1)],
                [
                    (1397, 1, 0x616264, 1, "nodamage_darkgrey.tga"),
                    (1397, 7, 0xD8D8D8, 0, "nodamage.tga"),
                ],
            )
            plain = folder / "nodamage.xds"
            dark_grey = folder / "nodamage_darkGrey.xds"
            plain.write_bytes(b"plain-sheet")
            dark_grey.write_bytes(b"darkgrey-sheet")

            # Cache-only port_car binds nodamage.xds -> loose nodamage_darkGrey.xds in context;
            # canonical plain nodamage.xds sitting at the car root must still be discovered!
            with fm.base_textures(folder, {"nodamage.xds": dark_grey}):
                sheets = fm.available_base_sheets(folder)
                self.assertEqual(sheets, {"nodamage_darkgrey.xds": dark_grey, "nodamage.xds": plain})
                self.assertTrue(fm.has_factory_livery(db, "KOE_Agera_11", folder=folder))
                picked = paint.pick_colours(paint.forza_colours(db, "KOE_Agera_11", folder))
                self.assertEqual([c.base_index for c in picked], [0, 1])
                self.assertEqual([paint.shade(c)["g_vec3TintColour3"][3] for c in picked], [1.0, 2.0])
                self.assertEqual(paint.active_base_textures(picked), ["nodamage_darkgrey.tga", "nodamage.tga"])
                self.assertEqual(
                    fm.resolve_base_paths(folder, paint.active_base_textures(picked), lod0=False),
                    [dark_grey, plain],
                )

    def test_cached_base_override_to_plain_original_keeps_grey_variant_distinct(self):
        from tests.test_base_texture_variants import _fixture

        from dsfforza.build import port_car

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, db = _fixture(root)
            # Default extraction stamps root nodamage.xds / nodamage_lod0.xds as nodamagegrey,
            # while keeping originals under base_textures/.
            folder = port_car.extract_car(source, "car", root, gamedb=db)
            overrides = port_car._cached_base_paths(folder, "nodamage")
            self.assertEqual(set(overrides), {"nodamage.xds", "nodamage_lod0.xds"})
            with fm.base_textures(folder, overrides):
                mains = fm.resolve_base_paths(folder, ["nodamage.tga", "nodamagegrey.tga"], lod0=False)
                lod0s = fm.resolve_base_paths(folder, ["nodamage.tga", "nodamagegrey.tga"], lod0=True)
            self.assertEqual([p.read_bytes() for p in mains], [b"plain", b"grey"])
            self.assertEqual([p.read_bytes() for p in lod0s], [b"plain cockpit", b"grey cockpit"])


class MultiBaseDecalsAndCockpitTests(unittest.TestCase):
    @staticmethod
    def _setup_synthetic_sheets(folder: Path, images_by_name: dict[str, np.ndarray]):
        """Write dummy .xds files and register them directly in fm._DECODED + decals._UNTILED_CACHE."""
        paths: dict[str, Path] = {}
        for rel, img in images_by_name.items():
            p = folder / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            h, w = img.shape[:2]
            dds_blob = dds.dds_file(img, w, h, mips=1, fourcc=b"DXT5")
            blocks = dds_blob[128 : 128 + w * h]
            p.write_bytes(blocks)
            st = p.stat()
            key = (str(p.resolve()), st.st_size, st.st_mtime_ns)
            fm._DECODED[key] = (w, h, img.tobytes())
            decals._UNTILED_CACHE[key] = (blocks, w, h, b"DXT5")
            paths[rel] = p
        return paths

    def test_union_coverage_varying_trim_and_multi_base_maco_validation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "car"
            folder.mkdir()
            # Provide minimal trim_media/shadersettings/normal.xml so `misc` and `plastic` are native trims.
            trim_dir = root / trims.FOLDER / "shadersettings"
            trim_dir.mkdir(parents=True)
            (trim_dir / "normal.xml").write_text(
                "<ShaderSettings>"
                '<misc><PaintScale value="1.0"/><SpecularAmount value="0.2"/><SpecularPower value="20"/>'
                '<SpecularColor r="1" g="1" b="1"/><FresnelScalar value="0.1"/><FresnelIndex value="1.65"/></misc>'
                '<plastic><PaintScale value="1.0"/><SpecularAmount value="0.2"/><SpecularPower value="20"/>'
                '<SpecularColor r="1" g="1" b="1"/><FresnelScalar value="0.0"/><FresnelIndex value="1.65"/></plastic>'
                "</ShaderSettings>",
                encoding="utf-8",
            )
            # Sheet 0: left half alpha 0, bottom-right `plastic` identical, top-right `misc` grey.
            # Sheet 1: left-top quadrant has alpha 255 (only on variant 1!), top-right `misc` red, bottom-right `plastic` identical.
            img0 = np.zeros((32, 32, 4), np.uint8)
            img0[0:12, 20:32] = [80, 80, 80, 255]  # misc (varies)
            img0[20:32, 20:32] = [40, 40, 40, 255]  # plastic (static)
            img1 = img0.copy()
            img1[2:10, 2:10] = [10, 20, 240, 255]  # body decal ONLY on sheet 1!
            img1[0:12, 20:32] = [240, 20, 20, 255]  # misc changes RGB on sheet 1!
            paths = self._setup_synthetic_sheets(
                folder,
                {
                    "nodamage.xds": img0,
                    "base_textures/nodamage.xds": img0,
                    "base_textures/nodamage_alt.xds": img1,
                },
            )

            # Body has two triangles: tri 0 in (2..10, 2..10) [alpha only on sheet 1], tri 1 in (2..10, 20..28) [alpha 0 on both].
            body_sec = _make_tri_section(
                "body",
                "body",
                [(0.1, 0.1), (0.25, 0.1), (0.1, 0.25), (0.1, 0.7), (0.25, 0.7), (0.1, 0.85)],
            )
            badge_sec = _make_tri_section("hooda", "badge", [(0.1, 0.1), (0.25, 0.1), (0.1, 0.25)])
            misc_sec = _make_tri_section("trim_var", "misc", [(0.7, 0.1), (0.9, 0.1), (0.7, 0.3)])
            plastic_sec = _make_tri_section("trim_fix", "plastic", [(0.7, 0.7), (0.9, 0.7), (0.7, 0.9)])
            sections = [body_sec, badge_sec, misc_sec, plastic_sec]

            plan = decals.plan(
                folder,
                sections,
                {1},
                ([], set()),
                base_paths=[paths["base_textures/nodamage.xds"], paths["base_textures/nodamage_alt.xds"]],
            )
            # Union coverage kept tri 0 (sheet 1 only) and dropped tri 1 (alpha 0 on all sheets).
            np.testing.assert_array_equal(plan.routes[id(body_sec.subsections[0])].selected, [True, False])
            # Varying `misc` shares multi-base `nodamage` (0 extra TEXCs); static `plastic` stays single-base cropped.
            self.assertEqual(plan.materials["misc"][0], fm.NODAMAGE)
            self.assertEqual(plan.materials["plastic"][0], "trim_plastic")
            self.assertEqual(plan.multi_textures[fm.NODAMAGE], [fm.NODAMAGE, f"{fm.NODAMAGE}#1"])
            self.assertNotIn("trim_plastic", plan.multi_textures)

            full, ext = _dummy_vehc(), _dummy_vehc()
            b_full, b_ext = _binding(_template()), _binding(_template())
            uids = decals.install(None, full, ext, (b_full, b_ext), plan, b"\x11\x22\x33\x44", trim_lods=({1}, {1}))
            self.assertIn(fm.NODAMAGE, uids)
            self.assertIn(f"{fm.NODAMAGE}#1", uids)
            sheet0 = bytes.fromhex(uids[fm.NODAMAGE])
            sheet1 = bytes.fromhex(uids[f"{fm.NODAMAGE}#1"])
            # Kind 2 defines zero local TEXCs (references kind 0's TEXCs).
            ext_drsp = child(child(ext, "MDXN"), "DRSP")
            ext_texcs = [e for e in ext_drsp.children if e.tag == "TEXC"]
            self.assertEqual(len(ext_texcs), 1)  # only the initial template TEXC

            # Check emitted MACOs and run upvh._check_decal_maco + dsfcar.shader_requirements!
            all_gpch = set(fx.UIDS.values()) | set(fx.TRIM_UIDS.values()) | set(fx.MULTI_BASE_UIDS.values())
            for kind, v_entry in ((0, full), (2, ext)):
                drsp = child(child(v_entry, "MDXN"), "DRSP")
                macos = {
                    leaf_bytes(None, child(e, "MATX"))
                    .split(b"\0", 1)[0]
                    .decode("latin-1")
                    .rsplit("\\", 1)[-1]
                    .removesuffix(".matxml"): e
                    for e in drsp.children
                    if e.tag == "MACO"
                }
                for mat_name, want_multi, want_depth in (
                    ("FORZA_Decal_body", True, False),
                    ("FORZA_Decal_badge", True, True),
                    ("FORZA_Decal_misc", True, False),
                    ("FORZA_Decal_plastic", False, False),
                ):
                    maco = macos[mat_name]
                    self.assertEqual(
                        upvh._check_decal_maco(None, kind, mat_name, maco, all_gpch, all_gpch),
                        ([], []),
                        f"kind {kind} {mat_name}",
                    )
                    passes = _marp_dict(maco)
                    check_passes = ls.COLOUR_PASSES | ({fx.CLEAN_DEPTH, fx.DAMAGED_DEPTH} if want_depth else set())
                    for pid, (gpch, params) in passes.items():
                        if pid not in check_passes:
                            continue
                        if want_multi:
                            self.assertIn(gpch, fx.MULTI_BASE_UIDS.values())
                            self.assertEqual(
                                [params[n][:8] for n in fx.BASE_TEXTURES],
                                [sheet0, sheet1, sheet0, sheet0, sheet0, sheet0, sheet0],
                            )
                        else:
                            self.assertIn(gpch, fx.TRIM_UIDS.values())
                            self.assertNotIn("g_texBase1", params)

            # Verify dsfcar capability gating: multi-base requires archive.multi_base_v1.
            def _pack_sp(maco) -> bytes:
                buf = io.BytesIO()
                chnk.write_chunk(buf, None, [_container("VEHC", [_container("MDXN", [_container("DRSP", [maco])])])])
                return buf.getvalue()

            full_macos = {
                leaf_bytes(None, child(e, "MATX"))
                .split(b"\0", 1)[0]
                .decode("latin-1")
                .rsplit("\\", 1)[-1]
                .removesuffix(".matxml"): e
                for e in child(child(full, "MDXN"), "DRSP").children
                if e.tag == "MACO"
            }
            self.assertIn(
                fx.MULTI_BASE_CAPABILITY, dsfcar.shader_requirements(_pack_sp(full_macos["FORZA_Decal_body"]))
            )
            self.assertNotIn(
                fx.MULTI_BASE_CAPABILITY, dsfcar.shader_requirements(_pack_sp(full_macos["FORZA_Decal_plastic"]))
            )

    def test_cockpit_union_packing_kind0_sharing_and_missing_lod0_fallback(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # 64x64 LOD0 sheets where artwork only occupies top-left 16x16 -> packs to 32x32!
            lod0_0 = np.zeros((64, 64, 4), np.uint8)
            lod0_0[4:12, 4:12] = [200, 10, 10, 255]
            lod0_1 = np.zeros((64, 64, 4), np.uint8)
            lod0_1[4:12, 4:12] = [10, 10, 200, 255]
            lod0_1[4:12, 16:24] = [0, 200, 50, 255]  # badge/stripe ONLY on variant 1!
            main_0 = np.zeros((32, 32, 4), np.uint8)
            main_1 = np.zeros((32, 32, 4), np.uint8)
            main_1[4:12, 4:12] = [255, 255, 0, 255]
            self._setup_synthetic_sheets(
                folder,
                {
                    "nodamage.xds": main_0,
                    "nodamage_LOD0.xds": lod0_0,
                    "base_textures/nodamage.xds": main_0,
                    "base_textures/nodamage_alt.xds": main_1,
                    "base_textures/nodamage_lod0.xds": lod0_0,
                    "base_textures/nodamage_alt_lod0.xds": lod0_1,
                },
            )
            hood = _make_tri_section(
                "hooda",
                "body",
                [(0.08, 0.08), (0.16, 0.08), (0.08, 0.16), (0.27, 0.08), (0.35, 0.08), (0.27, 0.16)],
                lod=0,
            )
            shell_sec = _make_tri_section("body", "body", [(0.15, 0.15), (0.35, 0.15), (0.15, 0.35)], lod=1)
            shared_uids = [b"\x01" * 8, b"\x02" * 8]
            plan = plan_cockpit_decals(
                folder,
                [hood],
                atlases=fm.AtlasCache(folder, lod0=True, read_only=True),
                classifier=fm.classify_cockpit,
                outside=lambda s: fm.is_cockpit_exterior(s.name),
                settings={},
                factory_livery=False,
                lod0=True,
                shell=[shell_sec],
                shell_lod=1,
                base_textures=["nodamage.tga", "nodamage_alt.tga"],
                shared_textures={fm.COCKPIT_MAIN[fm.NODAMAGE]: shared_uids},
            )
            # Both hood triangles kept (tri 0 on both sheets, tri 1 ONLY on sheet 1!).
            np.testing.assert_array_equal(plan.routes[id(hood.subsections[0])].selected, [True, True])
            # LOD0 packed smaller than 64x64 with 2 distinct sheets.
            self.assertEqual(plan.multi_textures[fm.NODAMAGE], [fm.NODAMAGE, f"{fm.NODAMAGE}#1"])
            self.assertLess(plan.layouts[fm.NODAMAGE].dst_size[0] * plan.layouts[fm.NODAMAGE].dst_size[1], 64 * 64)
            # Retained main-shell family shares kind-0 TEXCs (0 local bytes, identity layout).
            self.assertEqual(plan.shared_textures[fm.COCKPIT_MAIN[fm.NODAMAGE]], shared_uids)
            self.assertNotIn(fm.COCKPIT_MAIN[fm.NODAMAGE], plan.textures)
            self.assertIsNone(plan.layouts[fm.COCKPIT_MAIN[fm.NODAMAGE]].rects)

            # Install into kind-1 DRSP and verify MACO bindings.
            drsp = _dummy_drsp()
            _mat_uids, tex_uids, _ = decals.install_cockpit(None, drsp, _template(), plan, b"\x55\x66\x77\x88")
            self.assertEqual(set(tex_uids), {fm.NODAMAGE, f"{fm.NODAMAGE}#1"})
            macos = {
                leaf_bytes(None, child(e, "MATX"))
                .split(b"\0", 1)[0]
                .decode("latin-1")
                .rsplit("\\", 1)[-1]
                .removesuffix(".matxml"): e
                for e in drsp.children
                if e.tag == "MACO"
            }
            shell_passes = _marp_dict(macos["FORZA_Decal_main_ext_body"])
            for pid, (gpch, params) in shell_passes.items():
                if pid in ls.COLOUR_PASSES:
                    self.assertEqual(gpch, fx.MULTI_BASE_UIDS[fx.MULTI_BASE_NAMES[fx.EXTERIOR]])
                    self.assertEqual(params["g_texDiffuseMap"][:8], shared_uids[0])
                    self.assertEqual(params["g_texBase1"][:8], shared_uids[1])
                    self.assertEqual(params["g_texBase2"][:8], shared_uids[0])

            # Now remove nodamage_alt_lod0.xds (TOY_RAV4Sport_04 fallback): must keep 1 LOD0 TEXC, single-base!
            (folder / "base_textures" / "nodamage_alt_lod0.xds").unlink()
            plan_fb = plan_cockpit_decals(
                folder,
                [hood],
                atlases=fm.AtlasCache(folder, lod0=True, read_only=True),
                classifier=fm.classify_cockpit,
                outside=lambda s: fm.is_cockpit_exterior(s.name),
                settings={},
                factory_livery=False,
                lod0=True,
                base_textures=["nodamage.tga", "nodamage_alt.tga"],
            )
            self.assertNotIn(fm.NODAMAGE, plan_fb.multi_textures)
            self.assertEqual(set(plan_fb.textures), {fm.NODAMAGE})

    def test_non_unit_paint_scale_kept_when_all_alphas_zero(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "car"
            folder.mkdir()
            trim_dir = root / trims.FOLDER / "shadersettings"
            trim_dir.mkdir(parents=True)
            (trim_dir / "normal.xml").write_text(
                "<ShaderSettings>"
                '<misc><PaintScale value="0.5"/><SpecularAmount value="0.2"/><SpecularPower value="20"/>'
                '<SpecularColor r="1" g="1" b="1"/><FresnelScalar value="0.1"/><FresnelIndex value="1.65"/></misc>'
                "</ShaderSettings>",
                encoding="utf-8",
            )
            # Both sheets have alpha=0 everywhere in the triangle region, but RGB differs and PaintScale=0.5 != 1.
            img0 = np.zeros((32, 32, 4), np.uint8)
            img0[4:16, 4:16, :3] = [120, 120, 120]
            img1 = np.zeros((32, 32, 4), np.uint8)
            img1[4:16, 4:16, :3] = [220, 40, 40]
            paths = self._setup_synthetic_sheets(
                folder,
                {
                    "nodamage.xds": img0,
                    "base_textures/nodamage.xds": img0,
                    "base_textures/nodamage_alt.xds": img1,
                },
            )
            sec = _make_tri_section("trim_part", "misc", [(0.15, 0.15), (0.45, 0.15), (0.15, 0.45)])
            plan = decals.plan(
                folder,
                [sec],
                {1},
                ([], set()),
                base_paths=[paths["base_textures/nodamage.xds"], paths["base_textures/nodamage_alt.xds"]],
            )
            np.testing.assert_array_equal(plan.routes[id(sec.subsections[0])].selected, [True])
            self.assertEqual(plan.materials["misc"][0], fm.NODAMAGE)
            self.assertIn(fm.NODAMAGE, plan.multi_textures)

    def test_upvh_check_decal_maco_rejects_broken_multi_base_maco(self):
        sheet0, sheet1 = b"\x01" * 8, b"\x02" * 8
        all_gpch = set(fx.UIDS.values()) | set(fx.TRIM_UIDS.values()) | set(fx.MULTI_BASE_UIDS.values())
        spec = decals.Spec(
            mode=(1.0, 0.0, 0.0, 0.0), gloss=(0.2, 20.0, 0.1, 1.65), tint=(1.0, 1.0, 1.0, 1.0), clip=-1.0
        )
        good = decals._maco(None, _template(), b"\xaa" * 8, "FORZA_Decal_body", [sheet0, sheet1], spec, False)
        self.assertEqual(upvh._check_decal_maco(None, 0, "FORZA_Decal_body", good, all_gpch, all_gpch), ([], []))

        # Case 1: drop g_texBase6 from one colour pass -> rejected.
        broken_missing = decals._maco(None, _template(), b"\xaa" * 8, "FORZA_Decal_body", [sheet0, sheet1], spec, False)
        for marc in broken_missing.children:
            if marc.tag == "MARC":
                mh = leaf_bytes(None, child(marc, "MARH"))
                if struct.unpack_from("<I", mh, 0)[0] in ls.COLOUR_PASSES:
                    marc.children = [
                        p
                        for p in marc.children
                        if not (p.tag == "MARP" and leaf_bytes(None, p).startswith(b"g_texBase6\0"))
                    ]
                    break
        _miss, bad = upvh._check_decal_maco(None, 0, "FORZA_Decal_body", broken_missing, all_gpch, all_gpch)
        self.assertTrue(any("decal program, parameters or states" in msg for msg in bad))
        self.assertTrue(any("inconsistent multi-base texture bindings" in msg for msg in bad))

        # Case 2: mix single-base GPCH into one colour pass of a multi-base MACO -> rejected.
        broken_mixed = decals._maco(None, _template(), b"\xaa" * 8, "FORZA_Decal_body", [sheet0, sheet1], spec, False)
        for marc in broken_mixed.children:
            if marc.tag == "MARC":
                marh = child(marc, "MARH")
                mh = bytearray(leaf_bytes(None, marh))
                if struct.unpack_from("<I", mh, 0)[0] in ls.COLOUR_PASSES:
                    mh[16:24] = fx.UIDS[fx.EXTERIOR]
                    marh.payload = bytes(mh)
                    break
        _miss, bad = upvh._check_decal_maco(None, 0, "FORZA_Decal_body", broken_mixed, all_gpch, all_gpch)
        self.assertTrue(any("missing passes or inconsistent textures" in msg for msg in bad))

    def test_upvh_check_decal_maco_rejects_bad_marp_type_and_marh_count(self):
        sheet0, sheet1 = b"\x01" * 8, b"\x02" * 8
        all_gpch = set(fx.UIDS.values()) | set(fx.TRIM_UIDS.values()) | set(fx.MULTI_BASE_UIDS.values())
        spec = decals.Spec(
            mode=(1.0, 0.0, 0.0, 0.0), gloss=(0.2, 20.0, 0.1, 1.65), tint=(1.0, 1.0, 1.0, 1.0), clip=-1.0
        )

        # Case 1: wrong MARP type (3 instead of 9) on g_texBase1 -> rejected.
        broken_type = decals._maco(None, _template(), b"\xaa" * 8, "FORZA_Decal_body", [sheet0, sheet1], spec, False)
        for marc in broken_type.children:
            if (
                marc.tag == "MARC"
                and struct.unpack_from("<I", leaf_bytes(None, child(marc, "MARH")), 0)[0] in ls.COLOUR_PASSES
            ):
                for p in marc.children:
                    if p.tag == "MARP" and leaf_bytes(None, p).startswith(b"g_texBase1\0"):
                        raw = bytearray(leaf_bytes(None, p))
                        struct.pack_into("<I", raw, 48, 3)
                        p.payload = bytes(raw)
                        break
                break
        _miss, bad = upvh._check_decal_maco(None, 0, "FORZA_Decal_body", broken_type, all_gpch, all_gpch)
        self.assertTrue(any("decal program, parameters or states" in msg for msg in bad))

        # Case 2: truncated MARH +0x20 declared parameter count (1 instead of full MARP count) -> rejected.
        broken_count = decals._maco(None, _template(), b"\xaa" * 8, "FORZA_Decal_body", [sheet0, sheet1], spec, False)
        for marc in broken_count.children:
            if marc.tag == "MARC":
                marh = child(marc, "MARH")
                mh = bytearray(leaf_bytes(None, marh))
                if struct.unpack_from("<I", mh, 0)[0] in ls.COLOUR_PASSES:
                    struct.pack_into("<I", mh, 0x20, 1)
                    marh.payload = bytes(mh)
                    break
        _miss, bad = upvh._check_decal_maco(None, 0, "FORZA_Decal_body", broken_count, all_gpch, all_gpch)
        self.assertTrue(any("decal program, parameters or states" in msg for msg in bad))

        # Case 3: truncated MARH +0x20 declared count on a clipped multi-base depth pass -> rejected.
        clip_spec = decals.Spec(
            mode=(1.0, 0.0, 0.0, 0.0), gloss=(0.2, 20.0, 0.1, 1.65), tint=(1.0, 1.0, 1.0, 1.0), clip=0.5
        )
        broken_depth = decals._maco(
            None, _template(), b"\xaa" * 8, "FORZA_Decal_badge", [sheet0, sheet1], clip_spec, False
        )
        self.assertEqual(
            upvh._check_decal_maco(None, 0, "FORZA_Decal_badge", broken_depth, all_gpch, all_gpch), ([], [])
        )
        for marc in broken_depth.children:
            if marc.tag == "MARC":
                marh = child(marc, "MARH")
                mh = bytearray(leaf_bytes(None, marh))
                if struct.unpack_from("<I", mh, 0)[0] == fx.CLEAN_DEPTH:
                    struct.pack_into("<I", mh, 0x20, 2)
                    marh.payload = bytes(mh)
                    break
        _miss, bad = upvh._check_decal_maco(None, 0, "FORZA_Decal_badge", broken_depth, all_gpch, all_gpch)
        self.assertTrue(any("decal program, parameters or states" in msg for msg in bad))


if __name__ == "__main__":
    unittest.main()
