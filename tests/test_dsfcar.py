"""dsfcar: the distributed car package (format 1), written and checked on synthetic files."""

import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from dsfforza.build import builder_version, car_package, dsfcar
from dsfforza.formats import xds
from dsfforza.formats.chnk import Entry, write_chunk
from dsfforza.formats.vehicles import VSCT_RECORD


def leaf(tag: str, payload: bytes, align: int = 4) -> Entry:
    return Entry(tag=tag, offset=0, size=len(payload), version=0, align_log2=align, name=None, payload=payload)


def node(tag: str, children: list[Entry], align: int = 12) -> Entry:
    return Entry(tag=tag, offset=0, size=0, version=0, align_log2=align, name=None, children=children)


def vehc(car: int | None, nonr_pad: int = 0, fields: dict | None = None) -> Entry:
    """A VEHC; with a car, its model ID in the four fields of a full one, where the roster's
    573 packages hold them (NONR/VSRT/VSVH +0, NONR/VO3D +0, NONR/UPVH +0x14,
    NONR/SPSR/SPID +0). `fields` gives one field another value (None: leave it out)."""
    kids = [leaf("MODL", b"\0" * (16 + nonr_pad))]
    if car is not None:
        ids = {"VSVH": car, "VO3D": car, "UPVH": car, "SPID": car, **(fields or {})}
        if ids["VSVH"] is not None:
            kids.append(node("VSRT", [leaf("VSVH", struct.pack("<I12x", ids["VSVH"]))], align=4))
        if ids["VO3D"] is not None:
            kids.append(leaf("VO3D", struct.pack("<I4sII", ids["VO3D"], b"VO3D", 1, 0)))
        if ids["UPVH"] is not None:
            kids.append(leaf("UPVH", struct.pack("<20sI8x", b"UPVH", ids["UPVH"])))
        if ids["SPID"] is not None:
            kids.append(node("SPSR", [leaf("SPID", struct.pack("<I12x", ids["SPID"]))], align=4))
    return node("VEHC", [node("NONR", kids, align=4)])


def car_sp(
    path: Path, car: int = 1, host: int = 205, nonr_pad: int = 0, *, vsct: bool = True, fields: dict | None = None
) -> bytes:
    records = b"".join(VSCT_RECORD.pack(host, 1, 2, 3, b"host", *range(6)) for _ in range(3))
    entries = [vehc(car, nonr_pad, fields), vehc(None), vehc(None)]
    if vsct:
        entries.append(leaf("VSCT", records))
    with path.open("wb") as f:
        write_chunk(f, None, entries)
    return path.read_bytes()


def dds(w: int = 512, h: int = 256, fourcc: bytes = b"DXT5") -> bytes:
    head = bytearray(128)
    head[:4] = b"DDS "
    struct.pack_into("<II", head, 12, h, w)
    head[84:88] = fourcc
    return bytes(head) + b"\0" * (w * h)


def png(w: int, h: int) -> bytes:
    return xds.png_bytes(w, h, bytearray(w * h * 4))


def manifest(**over) -> dict:
    m = {
        "format": dsfcar.FORMAT,
        "format_version": 1,
        "key": "forza.fh1.TEST_Car_10",
        "version": 1,
        "car": {"file": "car.sp", "sha256": "0" * 64, "model_id": 1, "host": 205, "sound_host": 205},
        "names": {
            "display": "Test Car (2010)",
            "make": "TEST",
            "model": "CAR",
            "family": None,
            "year": 2010,
            "maker_group": "TEST",
        },
        "garage": {"speed": 0.5, "strength": 0.25, "drift": 1},
        "requires": ["archive.packages"],
        "source": {"pipeline": "test"},
    }
    m.update(over)
    return m


class DsfcarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sp = car_sp(self.tmp / "car.sp")
        self.images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}

    def write(self, m=None, sp=None, images=None) -> Path:
        return dsfcar.write(
            self.tmp / "p.dsfcar", m or manifest(), sp or self.sp, self.images if images is None else images
        )

    def rewrite(self, path: Path, member: str, data: bytes) -> None:
        """Replace one member of a package (to make it bad on purpose)."""
        with zipfile.ZipFile(path) as z:
            items = {n: z.read(n) for n in z.namelist()}
        items[member] = data
        with zipfile.ZipFile(path, "w") as z:
            for n, d in items.items():
                z.writestr(n, d)

    def test_round_trip(self):
        path = self.write()
        self.assertEqual(dsfcar.validate(path), [])
        m, sp, images = dsfcar.read(path)
        self.assertEqual(sp, self.sp)
        self.assertEqual(m["car"]["sha256"], dsfcar.sha256(self.sp))
        self.assertEqual(m["images"], {"picture": "picture.dds", "badge": "badge.png", "plate": "plate.png"})
        self.assertEqual(set(images), set(self.images))
        with zipfile.ZipFile(path) as z:
            self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist()))

    def test_images_optional(self):
        path = self.write(images={})
        self.assertEqual(dsfcar.validate(path), [])
        self.assertEqual(dsfcar.read(path)[0]["images"], {})

    def test_requires(self):
        """Packages from this pipeline ask for archive.ids too (the plugin writes the listed
        ID); one from before asks for archive.packages only and is still a valid package."""
        self.assertEqual(dsfcar.PIPELINE_REQUIRES, ["archive.packages", "archive.ids"])
        path = self.write(manifest(requires=list(dsfcar.PIPELINE_REQUIRES)))
        self.assertEqual(dsfcar.validate(path), [])
        self.assertEqual(dsfcar.requires_of(path), {"archive.packages", "archive.ids"})
        self.assertEqual(dsfcar.requires_of(self.write()), {"archive.packages"})
        bad = self.tmp / "bad.dsfcar"
        bad.write_bytes(b"x")
        self.assertEqual(dsfcar.requires_of(bad), set())
        with self.assertRaises(ValueError):  # the loader is always needed
            self.write(manifest(requires=["archive.ids"]))

    def test_nothing_global(self):
        for bad in ({"spool_id": 700}, {"glyphs": {"ModelGlyph": 300}}):
            with self.assertRaises(ValueError):
                self.write(manifest(**bad))
        m = manifest()
        m["car"]["ManufacturerGlyph"] = 259
        with self.assertRaises(ValueError):
            self.write(m)

    def test_manifest_fields(self):
        cases = [
            {"format": "zip"},
            {"format_version": 2},
            {"key": "Forza.fh1.X"},
            {"key": "forza.fh1"},
            {"version": 0},
            {"version": True},
            {"requires": []},
            {"requires": ["archive.packages", "teleport"]},
            {"garage": {"speed": 1.5}},
            {"garage": {"top_speed": 0.5}},
        ]
        for over in cases:
            with self.subTest(over=over):
                self.assertTrue(dsfcar.manifest_problems(manifest(**over)))
        for car in ({"model_id": 0}, {"model_id": 1000}, {"host": 304}, {"sound_host": -1}):
            m = manifest()
            m["car"].update(car)
            self.assertTrue(dsfcar.manifest_problems(m), car)
        m = manifest()
        del m["car"]["host"]
        self.assertTrue(dsfcar.manifest_problems(m))
        m = manifest()
        m["names"]["model"] = " "
        self.assertTrue(dsfcar.manifest_problems(m))
        self.assertEqual(dsfcar.manifest_problems(manifest()), [])

    def test_car_sp_checks(self):
        self.assertEqual(dsfcar.car_sp_problems(self.sp, 1, 205), [])
        self.assertTrue(any("model ID 1" in p for p in dsfcar.car_sp_problems(self.sp, 2, 205)))
        self.assertTrue(any("not the host" in p for p in dsfcar.car_sp_problems(self.sp, 1, 206)))
        no_vsct = car_sp(self.tmp / "n.sp", vsct=False)
        self.assertTrue(any("not VEHC, VEHC, VEHC, VSCT" in p for p in dsfcar.car_sp_problems(no_vsct)))
        big = car_sp(self.tmp / "b.sp", nonr_pad=dsfcar.NONR_LIMITS[0])
        self.assertTrue(any("slot buffer" in p for p in dsfcar.car_sp_problems(big)))
        self.assertTrue(dsfcar.car_sp_problems(b"nope" * 8))
        self.assertTrue(any("ends past the file" in p for p in dsfcar.car_sp_problems(self.sp[: len(self.sp) // 2])))

    def test_validate_members(self):
        path = self.write()
        self.rewrite(path, "car.sp", car_sp(self.tmp / "o.sp", car=2))
        problems = dsfcar.validate(path)
        self.assertTrue(any("SHA-256" in p for p in problems))
        self.assertTrue(any("model ID 2" in p for p in problems))
        path = self.write()
        self.rewrite(path, "extra.txt", b"hi")
        self.assertTrue(any("unexpected member" in p for p in dsfcar.validate(path)))
        path = self.write(images={dsfcar.BADGE: png(58, 58)})
        self.rewrite(path, dsfcar.PLATE, png(98, 34))
        self.assertTrue(any("not in images" in p for p in dsfcar.validate(path)))
        (self.tmp / "z.dsfcar").write_bytes(b"not a zip")
        self.assertTrue(dsfcar.validate(self.tmp / "z.dsfcar"))
        path = self.write()
        self.rewrite(path, "car.json", b"{")
        self.assertTrue(any("car.json" in p for p in dsfcar.validate(path)))

    def test_images_checked(self):
        bad = [
            {dsfcar.BADGE: png(99, 58)},  # wider than the glyph cell
            {dsfcar.PLATE: png(98, 35)},  # taller than nameplate()'s 34
            {dsfcar.BADGE: b"GIF89a"},
            {dsfcar.PICTURE: dds(256, 256)},
            {dsfcar.PICTURE: dds(fourcc=b"DXT1")},
        ]
        for images in bad:
            with self.subTest(images=list(images)):
                self.assertTrue(dsfcar.validate(self.write(images=images)))

    def test_emblem_member(self):
        """A package carries its garage card emblem as an image; a bad one fails validation."""
        path = self.write(images={**self.images, dsfcar.EMBLEM: dds()})
        self.assertEqual(dsfcar.validate(path), [])
        manifest, _, images = dsfcar.read(path)
        self.assertEqual(manifest["images"]["emblem"], dsfcar.EMBLEM)
        self.assertEqual(images[dsfcar.EMBLEM], dds())
        self.rewrite(path, dsfcar.EMBLEM, dds(256, 256))
        self.assertTrue(any(dsfcar.EMBLEM in p for p in dsfcar.validate(path)))

    def test_emblem_checked(self):
        """The emblem is the card atlas's size, one level of DXT5."""
        self.assertEqual(dsfcar.emblem_problems(dds()), [])
        mipped = bytearray(dds() + b"\0" * 4096)
        struct.pack_into("<I", mipped, 28, 2)
        for data in (dds(256, 256), dds(fourcc=b"DXT1"), bytes(mipped), dds()[:-1], b"not a DDS"):
            with self.subTest(size=len(data)):
                self.assertTrue(dsfcar.emblem_problems(data))

    def test_model_id_fields(self):
        """car.sp's full VEHC holds car.model_id once in each of VSVH, VO3D, SPID and UPVH:
        the fields dsfcars.asi writes the listed ID into."""
        import io

        from dsfforza.formats.chnk import read_chunk

        root = read_chunk(io.BytesIO(self.sp), 0)
        found = car_package.id_fields(io.BytesIO(self.sp), root.entries[0])
        self.assertEqual(sorted(found), [("SPID", 1), ("UPVH", 1), ("VO3D", 1), ("VSVH", 1)])
        self.assertEqual(car_package.id_fields(io.BytesIO(self.sp), root.entries[1]), [])
        mixed = car_sp(self.tmp / "m.sp", fields={"SPID": 7})
        self.assertEqual(dsfcar.car_sp_problems(mixed, 1, 205), ["car.sp: SPID holds model ID 7, the manifest says 1"])
        missing = car_sp(self.tmp / "u.sp", fields={"UPVH": None})
        self.assertTrue(any("model-ID fields" in p for p in dsfcar.car_sp_problems(missing, 1, 205)))

    def test_cli_validate(self):
        good = self.write()
        with self.assertRaises(SystemExit) as done:
            car_package.main(["validate", str(good)])
        self.assertEqual(done.exception.code, 0)
        bad = self.tmp / "bad.dsfcar"
        bad.write_bytes(b"x")
        with self.assertRaises(SystemExit) as done:
            car_package.main(["validate", str(good), str(bad)])
        self.assertEqual(done.exception.code, 1)

    def test_manifest_is_json_text(self):
        with zipfile.ZipFile(self.write()) as z:
            m = json.loads(z.read("car.json").decode("utf-8"))
        self.assertEqual(m["key"], "forza.fh1.TEST_Car_10")

    def test_source_builder_validation(self):
        """source.builder is optional (legacy packages stay valid); when present it must be a
        non-empty string."""
        self.assertEqual(dsfcar.manifest_problems(manifest()), [])
        self.assertIsNone(dsfcar.builder_of(manifest()))
        no_source = manifest()
        del no_source["source"]
        self.assertEqual(dsfcar.manifest_problems(no_source), [])
        self.assertIsNone(dsfcar.builder_of(no_source))
        for good in ("release v0.3.2", "git 0123456789abcdef", "git 0123456789abcdef+dirty"):
            m = manifest(source={"pipeline": "dsfforza", "game": "FH1", "media": "TEST_Car_10", "builder": good})
            self.assertEqual(dsfcar.manifest_problems(m), [], good)
            self.assertEqual(dsfcar.builder_of(m), good)
            path = self.write(m)
            self.assertEqual(dsfcar.validate(path), [])
            self.assertEqual(dsfcar.builder_of(dsfcar.read(path)[0]), good)
        for bad in ("", "   ", None, 123, True, [], {}):
            m = manifest(source={"pipeline": "dsfforza", "builder": bad})
            problems = dsfcar.manifest_problems(m)
            self.assertTrue(any("source.builder" in p for p in problems), repr(bad))
            self.assertIsNone(dsfcar.builder_of(m))
            with self.assertRaises(ValueError):
                self.write(m)

    def test_plate_source_validation(self):
        for source in ("vanilla", "emblem", "text"):
            self.assertEqual(dsfcar.manifest_problems(manifest(source={"plate_source": source})), [])
        for bad in ("", "stock", "Vanilla", None, 1, True, [], {}):
            with self.subTest(source=bad):
                problems = dsfcar.manifest_problems(manifest(source={"plate_source": bad}))
                self.assertTrue(any("source.plate_source" in problem for problem in problems))


class PackBuilderVersionTest(unittest.TestCase):
    """dsfcar.pack / car_package pack populate source.builder without altering car.sp bytes."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.build = self.tmp / "build"
        (self.build / "work").mkdir(parents=True)
        # Synthetic vanilla archive with host 205's 3 VSCT records.
        records = b"".join(VSCT_RECORD.pack(205, 1, 2, 3, b"host", *range(6)) for _ in range(3))
        table = b"VSCT" + struct.pack("<HH", 1, 3) + records
        self.vanilla = self.tmp / "dngvehicles.sp"
        with self.vanilla.open("wb") as f:
            write_chunk(f, None, [node("SSIC", [node("NONR", [leaf("VSCT", table)], align=4)])])
        # Synthetic work/<media>.chnk with 3 VEHC entries (model ID 1).
        with (self.build / "work" / "TEST_Car_10.chnk").open("wb") as f:
            write_chunk(f, None, [vehc(1), vehc(None), vehc(None)])
        self.dng = {
            "vanilla": str(self.vanilla),
            "cars": [
                {
                    "media": "TEST_Car_10",
                    "game": "FH1",
                    "name": "Test Car (2010)",
                    "year": 2010,
                    "spool_id": 1,
                    "host": 205,
                    "sound": {"sound_host": 205},
                    "handling": {"bars": {"Speed": 0.5, "Strength": 0.25, "Drift": 0.75}},
                }
            ],
        }
        (self.build / "dngvehicles.json").write_text(json.dumps(self.dng), encoding="utf-8")

    def fake_gui(self):
        class Image:
            def __init__(self, w, h, px):
                self.w, self.h, self.px = w, h, px

        gui = mock.MagicMock()
        gui.Image = Image
        gui.car_texts.return_value = {"TEST_Car_10": {"make": "TEST", "model": "CAR", "family": None, "year": 2010}}
        self.enterContext(mock.patch("dsfforza.game.gui_assets.car_texts", gui.car_texts))
        gui.dsf_make.return_value = "TEST"
        gui.logo_image.return_value = None
        gui.maker_badge.return_value = Image(32, 32, bytearray(32 * 32 * 4))
        gui.badge_glyph.side_effect = lambda img: img
        gui.picture_plate_keys.return_value = []
        gui.nameplate.return_value = Image(64, 24, bytearray(64 * 24 * 4))
        gui.emblem_texture.return_value = dds()
        gui.CARD_ATLAS_SIZE = (512, 256)
        gui.PICTURE_SIZE = (512, 256)
        gui.CELL = 99
        gui.BADGE_BOX = (98, 56)
        gui.TEXT_BADGE_H = 56
        return gui

    def pack_once(self, subdir: str, **kwargs) -> tuple[dict, bytes]:
        out_dir = self.tmp / subdir
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            paths = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, log=lambda *_: None, **kwargs)
        self.assertEqual(len(paths), 1)
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            m, sp, _ = dsfcar.read(paths[0])
        return m, sp

    def test_explicit_builder_and_car_sp_unchanged(self):
        m1, sp1 = self.pack_once("p1", builder="release v0.3.1")
        m2, sp2 = self.pack_once("p2", builder="release v0.3.2")
        self.assertEqual(m1["source"]["builder"], "release v0.3.1")
        self.assertEqual(m2["source"]["builder"], "release v0.3.2")
        self.assertEqual(sp1, sp2)

    def test_pack_uses_chunks_embedded_model_id_when_manifest_spool_id_differs(self):
        """A car reused from the store at ID 42 whose chunk still holds ID 1 packs with
        car.model_id == 1 (matching car.sp) and passes validation (#635)."""
        self.dng["cars"][0]["spool_id"] = 42
        (self.build / "dngvehicles.json").write_text(json.dumps(self.dng), encoding="utf-8")
        m, sp = self.pack_once("reused-id", builder="release v0.3.2")
        self.assertEqual(m["car"]["model_id"], 1)
        self.assertEqual(dsfcar.car_sp_problems(sp, model_id=1, host=205), [])

    def test_reads_builder_from_build_folder_and_falls_back_to_current(self):
        # Default fallback to builder_version.current() when the build folder records none.
        with mock.patch.object(builder_version, "current", return_value="git aaaa1111"):
            m, _ = self.pack_once("fallback")
        self.assertEqual(m["source"]["builder"], "git aaaa1111")
        # When current() is None too, source.builder is omitted cleanly.
        with mock.patch.object(builder_version, "current", return_value=None):
            m, _ = self.pack_once("none")
        self.assertNotIn("builder", m["source"])
        # work/<media>.job.json
        job_path = self.build / "work" / "TEST_Car_10.job.json"
        job_path.write_text(json.dumps({"builder": "git 11112222"}), encoding="utf-8")
        with mock.patch.object(builder_version, "current", return_value="git other"):
            m, _ = self.pack_once("from-job")
        self.assertEqual(m["source"]["builder"], "git 11112222")
        # pack/pack.json takes precedence over per-car job file
        pack_json = self.build / "pack" / "pack.json"
        pack_json.parent.mkdir(parents=True, exist_ok=True)
        pack_json.write_text(json.dumps({"builder": "git 33334444"}), encoding="utf-8")
        with mock.patch.object(builder_version, "current", return_value="git other"):
            m, _ = self.pack_once("from-pack")
        self.assertEqual(m["source"]["builder"], "git 33334444")
        # batch-report.json (reuse.builder or top-level builder) takes precedence
        report_path = self.build / "batch-report.json"
        report_path.write_text(json.dumps({"reuse": {"builder": "release v0.3.1"}}), encoding="utf-8")
        with mock.patch.object(builder_version, "current", return_value="git other"):
            m, _ = self.pack_once("from-report-reuse")
        self.assertEqual(m["source"]["builder"], "release v0.3.1")
        report_path.write_text(json.dumps({"builder": "release v0.3.2"}), encoding="utf-8")
        with mock.patch.object(builder_version, "current", return_value="git other"):
            m, _ = self.pack_once("from-report")
        self.assertEqual(m["source"]["builder"], "release v0.3.2")
        # Explicit builder overrides build folder files
        m, _ = self.pack_once("override", builder="release v0.4.0")
        self.assertEqual(m["source"]["builder"], "release v0.4.0")

    def test_cli_pack_passes_builder(self):
        out_dir = self.tmp / "cli-out"
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            car_package.main(["pack", "--build", str(self.build), "--out", str(out_dir), "--builder", "release v0.3.2"])
            m, _, _ = dsfcar.read(out_dir / "forza.fh1.TEST_Car_10.dsfcar")
        self.assertEqual(m["source"]["builder"], "release v0.3.2")


def _synthetic_gui_sp(path: Path, pictures: dict[str, bytes]) -> None:
    """Minimal CHNK gui.sp holding SPOI entries + SSIC/NONR/{UIDL, SPOL, SSLP}."""
    from dsfforza.formats.lua_scripts import crc

    entries = []
    uidl_rows = []
    spol_uids = []
    sslp_rows = []
    for idx, (name, pic_dds) in enumerate(pictures.items()):
        uid = struct.pack("<Q", 0x2D2E5AF000001200 + idx)
        texc = node("TEXC", [leaf("UIDC", uid), leaf("DXTC", pic_dds)], align=4)
        spoi = node("SPOI", [node("MDXN", [node("DRSP", [texc, leaf("MDID", uid)], align=4)], align=4)])
        entries.append(spoi)
        uidl_rows.append(struct.pack("<I", crc(name.lower())) + uid)
        spol_uids.append(uid)
        sslp_rows.append(struct.pack("<HHH", idx, idx, 0))
    uidl = struct.pack("<I", len(uidl_rows)) + b"".join(uidl_rows)
    spol = struct.pack("<I", len(spol_uids)) + b"".join(spol_uids)
    sslp_head = bytearray(0x1C)
    struct.pack_into("<H", sslp_head, 2, len(sslp_rows))
    sslp = bytes(sslp_head) + b"".join(sslp_rows)
    entries.append(node("SSIC", [node("NONR", [leaf("UIDL", uidl), leaf("SPOL", spol), leaf("SSLP", sslp)], align=4)]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        write_chunk(handle, None, entries)


class PackNoPackReusePicturesTest(PackBuilderVersionTest):
    """dsfcar.pack gets picture.dds (512x256 DXT5), badge.png, plate.png, emblem.dds without pack/pack.json."""

    def test_pre_lint_snapshot_survives_final_manifest(self):
        from dsfforza.game import gui_assets as g

        media = "TEST_Car_10"
        gui = self.fake_gui()
        texts = gui.car_texts.return_value
        plate = g.Nameplate("emblem", g.Image(6, 4, bytes(range(96))))
        cars = self.dng["cars"]
        g.write_nameplates(self.build / "gui", cars, texts, {media: plate}, {})
        # port_batch overlaps GUI and lint, then rewrites the manifest after lint.
        cars[0]["lint"] = "ok"
        (self.build / "dngvehicles.json").write_text(json.dumps(self.dng), encoding="utf-8")
        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(g, "car_texts", side_effect=AssertionError("unexpected name lookup")),
            mock.patch.object(g, "standalone_nameplates", side_effect=AssertionError("unexpected re-extraction")),
        ):
            [pkg] = dsfcar.pack(self.build, [media], self.tmp / "packages", jobs=1, log=lambda *_: None)
            manifest, _, images = dsfcar.read(pkg)
        self.assertEqual(manifest["source"]["plate_source"], "emblem")
        self.assertEqual(images["plate.png"], dsfcar._png_bytes(plate.image))
        # Serial builds see the final manifest before the GUI step.
        g.write_nameplates(self.tmp / "serial", cars, texts, {media: plate}, {})
        self.assertEqual(
            (self.build / "gui/nameplates.zip").read_bytes(), (self.tmp / "serial/nameplates.zip").read_bytes()
        )

    def test_nameplate_round_trip(self):
        """The very same pixels go to the picture, the HUD, the ZIP and both installer paths."""
        from tests.test_nameplates import xbox_dt

        from dsfforza.build import car_gui
        from dsfforza.game import gui_assets as g
        from dsfforza.game import plate_fonts

        models = {("TEST", "STOCK"): (91, "ID:10"), ("TEST", "CORVETTE"): (92, "ID:11")}
        makes = {"TEST": (33, "ID:1")}
        sheet = g.Image(100, 47, fill=(20, 35, 50, 255))
        font = sheet, {91: [91, 0, 0, 100, 47, 0, 1, 99, 99, 0]}
        media = "TEST_Car_10"
        cars = self.dng["cars"]
        face = plate_fonts.read_xbox(xbox_dt(), "FH1")
        for model, source in (("STOCK", "vanilla"), ("CORVETTE SPORT", "emblem"), ("CUSTOM", "text"), ("A", "text")):
            with self.subTest(model=model):
                gui = self.fake_gui()
                override = source == "text"
                if not override:
                    gui.car_texts.return_value[media]["model"] = model
                gui.car_texts.return_value[media]["family"] = "CORVETTE"
                texts = {media: dict(gui.car_texts.return_value[media], model=model)}
                emblems = {media: g.Image(6, 4, bytes(range(96)))} if source == "emblem" else {}
                with mock.patch.object(plate_fonts, "xbox_face", return_value=face):
                    resolved = g.resolve_nameplates(texts, models, font, emblems, cars=cars)
                if model == "A":
                    self.assertEqual(resolved[media].image.px, g.nameplate("A", face=face).px)
                    self.assertNotEqual(resolved[media].image.px, g.nameplate("A").px)
                self.assertEqual(resolved[media].source, source)
                narrow, small, _ = g.plan_glyphs(cars, texts, makes, models, [212], None, resolved=resolved)
                wide, glyphs, _ = g.plan_wide_glyphs(cars, texts, makes, models, None, resolved=resolved)
                if source == "vanilla":
                    self.assertNotIn("ModelGlyph", wide[media])
                    direct = g.vanilla_glyph(*font, narrow[media]["Model"], "plate")
                else:
                    direct = glyphs[wide[media]["ModelGlyph"]]
                    self.assertIs(direct, small[narrow[media]["Model"]])
                    self.assertIs(direct, resolved[media].image)
                g.write_nameplates(self.build / "gui", cars, texts, resolved, {media} if override else set())
                gui.car_texts.side_effect = AssertionError("GUI names must survive missing source discs")
                with (
                    mock.patch.object(dsfcar, "_gui", return_value=gui),
                    mock.patch.object(g, "standalone_nameplates", side_effect=AssertionError("already resolved")),
                ):
                    [pkg] = dsfcar.pack(self.build, [media], self.tmp / "packages", jobs=1, log=lambda *_: None)
                    manifest, _, images = dsfcar.read(pkg)
                self.assertEqual(manifest["source"]["plate_source"], source)
                self.assertEqual(manifest["names"]["model"], model)
                self.assertEqual(xds.png_rgba(images["plate.png"]), (direct.w, direct.h, direct.px))
                (self.tmp / "plate.png").write_bytes(images["plate.png"])
                car = {"id": 1, "folder": self.tmp, "manifest": manifest}
                with mock.patch.object(g, "vanilla_codes", return_value=(makes, models)):
                    hud, installed, *_ = car_gui.plan([car], {}, set(), set(), emblem=set())
                if source == "vanilla":
                    self.assertEqual(hud[1]["ModelName"], "ID:10")
                    self.assertNotIn("ModelGlyph", hud[1])
                    image = g.vanilla_glyph(*font, hud[1]["Model"], "plate")
                else:
                    image = installed[hud[1]["ModelGlyph"]]
                self.assertEqual((image.w, image.h, image.px), (direct.w, direct.h, direct.px))

    def test_plate_snapshot_and_package_invalidation(self):
        from dsfforza.game import gui_assets as g

        media = "TEST_Car_10"
        cars = self.dng["cars"]
        gui = self.fake_gui()
        texts = gui.car_texts.return_value
        picture = g.nameplate("CAR")
        old = self.tmp / "first" / "packages"
        index = old.parent / "pack" / dsfcar.PACKAGE_INDEX
        with mock.patch.object(dsfcar, "_gui", return_value=gui):
            # Even identical PNG bytes must not reuse a package with the wrong provenance.
            for n, (source, image) in enumerate(
                [("text", picture), ("emblem", picture), ("emblem", g.Image(4, 3, fill=(40, 50, 60, 255)))]
            ):
                g.write_nameplates(self.build / "gui", cars, texts, {media: g.Nameplate(source, image)}, {})
                [pkg] = dsfcar.pack(
                    self.build,
                    [media],
                    old if not n else self.tmp / f"next{n}",
                    jobs=1,
                    reuse_dirs=[old] if n else None,
                    reuse_index_path=None if n else index,
                    log=lambda *_: None,
                )
                manifest, _, images = dsfcar.read(pkg)
                self.assertEqual(manifest["source"]["plate_source"], source)
                self.assertEqual(images["plate.png"], dsfcar._png_bytes(image))
            # A new manifest can reuse a media name and still have different inputs.
            changed = [dict(cars[0], spool_id=3)]
            with (
                mock.patch.object(g.emblem_jobs, "_forza_car_cache_dir", return_value=None),
                mock.patch.object(g.plate_fonts, "xbox_face", return_value=None),
            ):
                result = dsfcar._package_plates(self.build, changed, {}, None, None)
            self.assertEqual(result[media], ("text", dsfcar._png_bytes(picture)))

    def test_old_build_resolves_again_despite_cached_text(self):
        from dsfforza.game import gui_assets as g

        media = "TEST_Car_10"
        gui = self.fake_gui()
        stale = {json.dumps(["plate", *k]): g.Image(2, 2) for k in g.picture_plate_keys("CAR")}
        emblem = g.Image(7, 4, fill=(40, 100, 220, 255))
        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(g.emblem_jobs, "_forza_car_cache_dir", return_value=None),
            mock.patch.object(g.plate_fonts, "xbox_face", return_value=None),
        ):
            [old] = dsfcar.pack(self.build, [media], self.tmp / "old", image_cache=stale, jobs=1)
            manifest, _, images = dsfcar.read(old)
            self.assertEqual(manifest["source"]["plate_source"], "text")
            self.assertEqual(images["plate.png"], dsfcar._png_bytes(g.nameplate("CAR")))
            with mock.patch.object(g.nameplates, "_collect_emblem_plates", return_value={media: emblem}):
                [new] = dsfcar.pack(self.build, [media], self.tmp / "new", image_cache=stale, jobs=1)
            manifest, _, images = dsfcar.read(new)
            self.assertEqual(manifest["source"]["plate_source"], "emblem")
            self.assertEqual(images["plate.png"], dsfcar._png_bytes(emblem))

    def test_pack_reads_picture_from_pack_pictures_without_pack_json(self):
        pic = dds(512, 256, b"DXT5")
        pic_path = self.build / "pack" / "pictures" / "dsfforza_test_car_10.dds"
        pic_path.parent.mkdir(parents=True, exist_ok=True)
        pic_path.write_bytes(pic)
        gui = self.fake_gui()
        out_dir = self.tmp / "from-pack-pictures"
        with mock.patch.object(dsfcar, "_gui", return_value=gui):
            [pkg] = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, log=lambda *_: None)
            self.assertEqual(dsfcar.validate(pkg), [])
            m, _, images = dsfcar.read(pkg)
        self.assertEqual(set(images), {dsfcar.PICTURE, dsfcar.BADGE, dsfcar.PLATE, dsfcar.EMBLEM})
        self.assertEqual(m["images"], dsfcar.IMAGE_MEMBERS)
        self.assertEqual(images[dsfcar.PICTURE], pic)
        self.assertEqual(dsfcar.dds_info(images[dsfcar.PICTURE])[:3], (512, 256, b"DXT5"))
        gui.ForzaUI.of.return_value.close.assert_called_once()

    def test_pack_falls_back_to_gui_sp_when_pack_pictures_absent(self):
        pic = bytearray(dds(512, 256, b"DXT5"))
        pic[128:136] = b"FROMGUIS"
        pic_bytes = bytes(pic)
        _synthetic_gui_sp(self.build / "gui" / "gui.sp", {"dsfforza_test_car_10": pic_bytes})
        out_dir = self.tmp / "from-gui-sp"
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            [pkg] = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, log=lambda *_: None)
            self.assertEqual(dsfcar.validate(pkg), [])
            m, _, images = dsfcar.read(pkg)
        self.assertEqual(set(images), {dsfcar.PICTURE, dsfcar.BADGE, dsfcar.PLATE, dsfcar.EMBLEM})
        self.assertEqual(m["images"], dsfcar.IMAGE_MEMBERS)
        self.assertEqual(images[dsfcar.PICTURE], pic_bytes)
        self.assertEqual(dsfcar.dds_info(images[dsfcar.PICTURE])[:3], (512, 256, b"DXT5"))

    def test_pack_prefers_pack_pictures_over_gui_sp(self):
        gui_pic = bytearray(dds(512, 256, b"DXT5"))
        gui_pic[128:136] = b"FROMGUIS"
        _synthetic_gui_sp(self.build / "gui" / "gui.sp", {"dsfforza_test_car_10": bytes(gui_pic)})
        disk_pic = bytearray(dds(512, 256, b"DXT5"))
        disk_pic[128:136] = b"FROMDISK"
        pic_path = self.build / "pack" / "pictures" / "dsfforza_test_car_10.dds"
        pic_path.parent.mkdir(parents=True, exist_ok=True)
        pic_path.write_bytes(bytes(disk_pic))
        out_dir = self.tmp / "prefers-disk"
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            [pkg] = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, log=lambda *_: None)
            self.assertEqual(dsfcar.validate(pkg), [])
            _, _, images = dsfcar.read(pkg)
        self.assertEqual(images[dsfcar.PICTURE], bytes(disk_pic))

    def test_read_for_install_accepts_prevalidated_summary_without_reinflating(self):
        out_dir = self.tmp / "prevalidated"
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            [pkg] = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, compression="deflate", log=lambda *_: None)
            m1, sp1, imgs1, uids1, sids1 = dsfcar.read_for_install(pkg)
            summary = dsfcar.inspect_car_sp(sp1, collect_uids=True, collect_sound_ids=True)
            self.assertEqual(summary.car_sp_sha256, dsfcar.sha256(sp1))
            with mock.patch.object(dsfcar, "inspect_car_sp", side_effect=AssertionError("should reuse summary")):
                m2, sp2, imgs2, uids2, sids2 = dsfcar.read_for_install(pkg, summary=summary)
        self.assertEqual((m1, sp1, imgs1, uids1, sids1), (m2, sp2, imgs2, uids2, sids2))

    def test_read_for_install_rejects_swapped_or_unbound_summary(self):
        """PR #934 #4: CarSpSummary is trusted ONLY when bound to the exact car.sp SHA-256."""
        from dataclasses import replace

        out_dir = self.tmp / "swapped"
        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            [pkg] = dsfcar.pack(self.build, ["TEST_Car_10"], out_dir, compression="deflate", log=lambda *_: None)
            _m, sp, _imgs, real_uids, real_sids = dsfcar.read_for_install(pkg)
            real_summary = dsfcar.inspect_car_sp(sp, collect_uids=True, collect_sound_ids=True)
            fake_uids = frozenset({b"\xde\xad\xbe\xef\x00\x00\x00\x01"})
            fake_sids = frozenset({0x12345678})

            # Unbound summary (empty car_sp_sha256) must NOT be trusted.
            unbound = replace(real_summary, defined_uids=fake_uids, sound_ids=fake_sids, car_sp_sha256="")
            _, _, _, got_uids, got_sids = dsfcar.read_for_install(pkg, summary=unbound)
            self.assertEqual((got_uids, got_sids), (real_uids, real_sids))

            # Swapped summary (different car_sp_sha256) must NOT be trusted.
            swapped = replace(real_summary, defined_uids=fake_uids, sound_ids=fake_sids, car_sp_sha256="0" * 64)
            _, _, _, got_uids2, got_sids2 = dsfcar.read_for_install(pkg, summary=swapped)
            self.assertEqual((got_uids2, got_sids2), (real_uids, real_sids))

    def test_pack_uses_in_memory_image_cache_ignoring_stale_pack_json(self):
        """PR #934 #6: passing image_cache avoids reading stale pack/pack.json from disk."""
        pack_dir = self.build / "pack"
        pack_dir.mkdir(parents=True, exist_ok=True)
        (pack_dir / "pack.json").write_text(json.dumps({"images": {'["logo", "TEST"]': "stale.img"}}), encoding="utf-8")
        gui = self.fake_gui()
        in_mem_logo = gui.Image(16, 16, bytearray(16 * 16 * 4))
        out_dir = self.tmp / "in-mem-img"
        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(dsfcar, "_build_images_index", side_effect=AssertionError("must not read pack.json")),
        ):
            [pkg] = dsfcar.pack(
                self.build,
                ["TEST_Car_10"],
                out_dir,
                image_cache={json.dumps(["logo", "TEST"]): in_mem_logo},
                log=lambda *_: None,
            )
            self.assertEqual(dsfcar.validate(pkg), [])
        gui.badge_glyph.assert_called_with(in_mem_logo)

    def test_pack_small_batch_respects_jobpool_and_disables_nested_compression(self):
        """PR #934 #7: small-batch pack leases jobpool slots, honors capacity()==1 and jobs=1
        without spawning extra compression threads, and passes parallel=False when package-level
        parallelism is active."""
        from dsfforza.build import car_compression, jobpool

        car2 = dict(self.dng["cars"][0], media="TEST_Car_11", spool_id=2)
        self.dng["cars"].append(car2)
        (self.build / "dngvehicles.json").write_text(json.dumps(self.dng), encoding="utf-8")
        (self.build / "work" / "TEST_Car_11.chnk").write_bytes((self.build / "work" / "TEST_Car_10.chnk").read_bytes())

        gui = self.fake_gui()
        gui.car_texts.side_effect = lambda cars, _isos=None: {
            c["media"]: {"make": "TEST", "model": c["media"], "family": None, "year": 2010} for c in cars
        }

        # 1. Under capacity() == 1 (e.g. VM hold), small batch runs serially AND compress_car_sp
        # never spawns a ThreadPoolExecutor.
        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(jobpool, "capacity", return_value=1),
            mock.patch.object(
                car_compression, "ThreadPoolExecutor", side_effect=AssertionError("must stay serial at capacity=1")
            ),
        ):
            dsfcar.pack(
                self.build,
                ["TEST_Car_10", "TEST_Car_11"],
                self.tmp / "cap1",
                compression="deflate",
                jobs=4,
                log=lambda *_: None,
            )

        # 2. Under jobs=1, compress_car_sp receives parallel=False even when capacity() > 1.
        seen_parallel_j1: list[bool] = []
        real_compress = car_compression.compress_car_sp

        def spy_compress_j1(data, mode="deflate", **kw):
            seen_parallel_j1.append(kw.get("parallel", True))
            return real_compress(data, mode, **kw)

        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(jobpool, "capacity", return_value=4),
            mock.patch.object(car_compression, "compress_car_sp", side_effect=spy_compress_j1),
        ):
            dsfcar.pack(
                self.build,
                ["TEST_Car_10", "TEST_Car_11"],
                self.tmp / "jobs1",
                compression="deflate",
                jobs=1,
                log=lambda *_: None,
            )
        self.assertEqual(seen_parallel_j1, [False, False])

        # 3. With package-level parallelism (capacity >= 2, jobs >= 2), small batch leases slots
        # through _leased_thread_pool and disables nested compression (parallel=False).
        seen_parallel_multi: list[bool] = []
        leased_caps: list[int] = []
        real_leased = dsfcar._leased_thread_pool

        def spy_leased(label, cap):
            leased_caps.append(cap)
            return real_leased(label, cap)

        def spy_compress_multi(data, mode="deflate", **kw):
            seen_parallel_multi.append(kw.get("parallel", True))
            return real_compress(data, mode, **kw)

        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(jobpool, "capacity", return_value=4),
            mock.patch.object(dsfcar, "_leased_thread_pool", side_effect=spy_leased),
            mock.patch.object(car_compression, "compress_car_sp", side_effect=spy_compress_multi),
        ):
            dsfcar.pack(
                self.build,
                ["TEST_Car_10", "TEST_Car_11"],
                self.tmp / "cap4",
                compression="deflate",
                jobs=4,
                log=lambda *_: None,
            )
        self.assertEqual(leased_caps, [2])
        self.assertEqual(seen_parallel_multi, [False, False])

        # 4. Single-car pack with jobs=2 and capacity=4 passes max_workers=2 to compress_car_sp
        # (never exceeding --jobs).
        seen_single: list[tuple[bool, int | None]] = []

        def spy_compress_single(data, mode="deflate", **kw):
            seen_single.append((kw.get("parallel", True), kw.get("max_workers")))
            return real_compress(data, mode, **kw)

        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(jobpool, "capacity", return_value=4),
            mock.patch.object(car_compression, "compress_car_sp", side_effect=spy_compress_single),
        ):
            dsfcar.pack(
                self.build,
                ["TEST_Car_10"],
                self.tmp / "single_j2",
                compression="deflate",
                jobs=2,
                log=lambda *_: None,
            )
        self.assertEqual(seen_single, [(True, 2)])

        # 5. Duplicate media names in one pack call must NEVER deadlock by leasing an outer pool
        # and then requesting a nested compression lease.
        leased_dup: list[int] = []
        seen_dup: list[tuple[bool, int | None]] = []

        def spy_leased_dup(label, cap):
            leased_dup.append(cap)
            return real_leased(label, cap)

        def spy_compress_dup(data, mode="deflate", **kw):
            seen_dup.append((kw.get("parallel", True), kw.get("max_workers")))
            return real_compress(data, mode, **kw)

        with (
            mock.patch.object(dsfcar, "_gui", return_value=gui),
            mock.patch.object(jobpool, "capacity", return_value=2),
            mock.patch.object(dsfcar, "_leased_thread_pool", side_effect=spy_leased_dup),
            mock.patch.object(car_compression, "compress_car_sp", side_effect=spy_compress_dup),
        ):
            out_dup = dsfcar.pack(
                self.build,
                ["TEST_Car_10", "TEST_Car_10"],
                self.tmp / "dup_media",
                compression="deflate",
                jobs=2,
                log=lambda *_: None,
            )
        self.assertEqual(len(out_dup), 2)
        self.assertEqual(leased_dup, [])  # 1 unique car -> no outer pool lease
        self.assertEqual(seen_dup, [(True, 2)])

    def test_pack_dsfz_v2_zstd_and_zstd_f1_capabilities(self):
        """dsfcar.pack with zstd / zstd-f1 emits archive.compressed_packages_v2 (not v1)
        and passes validate, requires_of, read, and read_for_install."""
        from dsfforza.build import car_compression

        with mock.patch.object(dsfcar, "_gui", return_value=self.fake_gui()):
            [pkg_plain] = dsfcar.pack(
                self.build, ["TEST_Car_10"], self.tmp / "v2-off", compression="off", log=lambda *_: None
            )
            _, plain_sp, _ = dsfcar.read(pkg_plain)
            for mode, expected_codec in (
                ("zstd", car_compression.CODEC_ZSTD),
                ("zstd-f1", car_compression.CODEC_ZSTD_F1),
            ):
                [pkg] = dsfcar.pack(
                    self.build,
                    ["TEST_Car_10"],
                    self.tmp / f"v2-{mode}",
                    compression=mode,
                    log=lambda *_: None,
                )
                self.assertEqual(dsfcar.validate(pkg), [])
                reqs = dsfcar.requires_of(pkg)
                self.assertIn(car_compression.CAPABILITY_V2, reqs)
                self.assertNotIn(car_compression.CAPABILITY, reqs)
                m, sp, _, _, _ = dsfcar.read_for_install(pkg)
                info = car_compression.parse_dsfz(sp)
                self.assertEqual((info.format_version, info.codec), (2, expected_codec))
                self.assertIn(car_compression.CAPABILITY_V2, m["requires"])
                self.assertNotIn(car_compression.CAPABILITY, m["requires"])
                self.assertEqual(car_compression.decompress_car_sp(sp), plain_sp)


if __name__ == "__main__":
    unittest.main()
