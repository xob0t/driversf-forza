"""car_manager: install, upgrade, enable, disable, remove and verify car packages in a
fake game folder (synthetic archive and packages, no game data)."""

import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_dsfcar import car_sp, dds, leaf, manifest, node, png

from dsfforza.build import car_manager, car_package, clone_vehicle, dsfcar, install_ops
from dsfforza.formats.chnk import write_chunk
from dsfforza.formats.vehicles import SSLP_RECORD, VSCT_RECORD


def _uid(seed: int) -> bytes:
    """Deterministic 8-byte UID shaped like vanilla/Forza resource UIDs."""
    return clone_vehicle.vanilla_like_uid(struct.pack("<I", seed >> 12), (seed & 0xFFF) or 1)


def _windows_lock(code: int) -> PermissionError:
    error = PermissionError("folder in use")
    error.winerror = code
    return error


def _modl_bytes(part_uids: list[bytes]) -> bytes:
    """Minimal valid MODL leaf holding `part_uids` at each 0x60-byte part record's +0x40."""
    if not part_uids:
        return b"\0" * 16
    buf = bytearray(0x10 + len(part_uids) * 0x60)
    struct.pack_into("<I", buf, 0, len(part_uids))
    for i, uid in enumerate(part_uids):
        buf[0x10 + i * 0x60 + 0x40 : 0x10 + i * 0x60 + 0x48] = uid
    return bytes(buf)


def _vehc_with_uids(
    car: int | None,
    *,
    resources: dict[str, list[bytes]] | None = None,
    parts: list[bytes] | None = None,
    sbak: bytes | None = None,
) -> object:
    """Synthetic VEHC with optional DRSP resource UIDs, MODL part UIDs, and SBAK bank."""
    nonr_kids = [leaf("MODL", _modl_bytes(parts or []))]
    if car is not None:
        vsrt_kids = [leaf("VSVH", struct.pack("<I12x", car))]
        if sbak is not None:
            vsrt_kids.append(leaf("SBAK", sbak))
        nonr_kids.extend(
            [
                node("VSRT", vsrt_kids, align=4),
                leaf("VO3D", struct.pack("<I4sII", car, b"VO3D", 1, 0)),
                leaf("UPVH", struct.pack("<20sI8x", b"UPVH", car)),
                node("SPSR", [leaf("SPID", struct.pack("<I12x", car))], align=4),
            ]
        )
    vehc_kids = [node("NONR", nonr_kids, align=4)]
    if resources:
        drsp_kids = []
        for tag, uids in resources.items():
            head_tag = clone_vehicle.UID_HEADERS[tag]
            for uid in uids:
                drsp_kids.append(node(tag, [leaf(head_tag, uid + b"\0" * 8)], align=4))
        vehc_kids.append(node("MDXN", [node("DRSP", drsp_kids, align=4)], align=4))
    return node("VEHC", vehc_kids)


def _car_sp_with_uids(
    path: Path,
    *,
    car: int = 1,
    host: int = 205,
    v0_resources: dict[str, list[bytes]] | None = None,
    v0_parts: list[bytes] | None = None,
    v1_resources: dict[str, list[bytes]] | None = None,
    v1_parts: list[bytes] | None = None,
    v2_resources: dict[str, list[bytes]] | None = None,
    v2_parts: list[bytes] | None = None,
    sbak: bytes | None = None,
) -> bytes:
    records = b"".join(VSCT_RECORD.pack(host, 1, 2, 3, b"host", *range(6)) for _ in range(3))
    entries = [
        _vehc_with_uids(car, resources=v0_resources, parts=v0_parts, sbak=sbak),
        _vehc_with_uids(None, resources=v1_resources, parts=v1_parts),
        _vehc_with_uids(None, resources=v2_resources, parts=v2_parts),
        leaf("VSCT", records),
    ]
    with path.open("wb") as f:
        write_chunk(f, None, entries)
    return path.read_bytes()


def _synthetic_sbak(bank_id: int, event_id: int, *, name: str) -> bytes:
    """Minimal valid Wwise v48 SBAK with one Event and STID bank name."""
    from dsfforza.formats import wwise_bank as wb

    bkhd = struct.pack("<IIII", wb.VERSION, bank_id, 0, 0)
    stid_b = name.encode("ascii")
    stid = struct.pack("<IIIB", 1, 1, bank_id, len(stid_b)) + stid_b
    ev = wb.HircObject(4, event_id, struct.pack("<I", 0))
    bank = wb.Bank([["BKHD", bkhd], ["HIRC", b""], ["STID", stid]], [], [ev])
    bank.reparse()
    return bank.build()


def archive(
    path: Path,
    ids: list[int],
    *,
    vehcs: list[tuple[dict[str, list[bytes]] | None, list[bytes] | None]] | None = None,
    sbaks: list[bytes] | None = None,
) -> None:
    """A vehicle archive whose SSLP has kind 0, 1 and 2 records for each base ID,
    plus optional VEHC entries defining resource/part UIDs and/or SBAK banks."""
    records = b"".join(SSLP_RECORD.pack(i + 1000 * k, 3 * n + k, k) for n, i in enumerate(ids) for k in range(3))
    head = struct.pack("<HH", 0, 3 * len(ids)) + struct.pack("<III", 0x6D000, 0x1000, 0x1000) + b"\0" * 12
    entries = [_vehc_with_uids(None, resources=res, parts=pts) for res, pts in (vehcs or [])]
    entries += [_vehc_with_uids(62 + i, sbak=sbak) for i, sbak in enumerate(sbaks or [])]
    entries.append(node("SSIC", [node("NONR", [leaf("SSLP", head + records)], align=4)]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        write_chunk(f, None, entries)


def plugin(game: Path, capabilities: str | None = "archive.packages archive.ids lua.packages") -> None:
    """A stand-in plugins/dsfcars.asi: some DLL-like bytes with the capability marker
    (tools/asi/src/patch.h); None: a plugin from before the marker."""
    path = game / car_manager.PLUGIN
    path.parent.mkdir(parents=True, exist_ok=True)
    marker = b"" if capabilities is None else car_manager.CAPABILITIES_MARKER + capabilities.encode() + b"\0"
    path.write_bytes(b"MZ" + b"\0" * 200 + b"dsfcars.asi %s, ini %s\0" + marker + b"\0" * 64)


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = self.tmp / "game"
        env_patch = mock.patch.dict(
            os.environ, {car_manager.ARCHIVE_UID_CACHE_ENV: str(self.tmp / "archive-uids.json")}
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(car_manager._ARCHIVE_UIDS_CACHE.clear)
        self.addCleanup(car_manager._ARCHIVE_SOUND_IDS_CACHE.clear)
        car_manager._ARCHIVE_UIDS_CACHE.clear()
        car_manager._ARCHIVE_SOUND_IDS_CACHE.clear()
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 4, 62])
        plugin(self.game)
        self.lines = []

    def package(
        self,
        media: str,
        version: int = 1,
        car: int = 1,
        host: int = 205,
        *,
        builder: str | None = None,
        nonr_pad: int = 0,
        tag: str = "",
    ) -> Path:
        sp = car_sp(self.tmp / f"{media}{tag}.sp", car=car, host=host, nonr_pad=nonr_pad)
        m = manifest(key=f"forza.fh1.{media}", version=version)
        m["car"].update(model_id=car, host=host)
        source = {"pipeline": "test", "game": "FH1", "media": media}
        if builder is not None:
            source["builder"] = builder
        m["source"] = source
        images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
        return dsfcar.write(self.tmp / f"{media}-v{version}{tag}.dsfcar", m, sp, images)

    def manager(self) -> car_manager.Manager:
        return car_manager.Manager(self.game, log=self.lines.append)

    def listed(self) -> dict[int, str]:
        text = (self.game / car_manager.CARS_DIR / car_manager.LIST).read_text()
        return {int(a): b for a, b in (line.split(maxsplit=1) for line in text.splitlines() if line[:1].isdigit())}

    def test_extended_assignments_require_runtime_support(self):
        m = self.manager()
        package = self.package("CAR_A_10")
        key = "forza.fh1.CAR_A_10"
        m.state["ids"] = {f"other.{i}": i for i in range(1, 1000)}
        with self.assertRaisesRegex(SystemExit, "archive.roster_2k"):
            m.install(package)
        self.assertNotIn(key, m.state["ids"])
        self.assertNotIn(key, m.state["cars"])
        self.assertFalse(m.sp_path(key).exists())
        plugin(self.game, "archive.packages archive.ids lua.packages archive.roster_2k")
        m.install(package)
        self.assertEqual(m.state["ids"][key], 1000)
        self.assertEqual(m.sp_path(key).read_bytes(), dsfcar.read(package)[1])
        self.assertEqual(m.verify(), [])
        plugin(self.game)
        self.assertIn("archive.roster_2k", str(m.verify()))
        m.set_enabled(key, enabled=False)
        with self.assertRaisesRegex(SystemExit, "archive.roster_2k"):
            m.set_enabled(key, enabled=True)
        self.assertFalse(m.state["cars"][key]["enabled"])
        with self.assertRaisesRegex(SystemExit, "archive.roster_2k"):
            m.install(package)
        self.assertEqual(m.state["ids"][key], 1000)

    def test_extended_garage_capacity(self):
        m = self.manager()
        plugin(self.game, "archive.packages archive.ids lua.packages archive.roster_2k")
        # 150 base IDs in the stock archive plus the Felony Rework reservations.
        archive(m.archive, list(range(1, 151)))
        taken = m.taken()
        available = [i for i in car_manager.id_order() if i not in taken]
        self.assertEqual(len(available), 2048)
        self.assertEqual(available[-1], 2200)
        m.state["ids"] = {f"reserved.{i}": i for i in available[:-1]}
        self.assertEqual(m.allocate("last"), 2200)
        with self.assertRaisesRegex(SystemExit, "no free model ID"):
            m.allocate("overflow")
        m.state["ids"]["bad"] = 2201
        with self.assertRaisesRegex(SystemExit, "invalid installed model ID"):
            m.allocate("bad")

    def test_install_allocates_free_ids(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        self.assertEqual((m.state["cars"][a]["id"], m.state["cars"][b]["id"]), (3, 5))  # 1, 2, 4 are the archive's
        self.assertEqual(
            self.listed(),
            {3: r"dsfcars\cars\forza.fh1.CAR_A_10\car.sp", 5: r"dsfcars\cars\forza.fh1.CAR_B_10\car.sp"},
        )
        # car.sp is the package's, byte for byte: both hold their builder's ID 1, and the
        # plugin writes 3 and 5 into the data it serves.
        for key in (a, b):
            installed = (self.game / car_manager.CARS_DIR / key / "car.sp").read_bytes()
            self.assertEqual(installed, dsfcar.read(self.tmp / f"{key.split('.')[-1]}-v1.dsfcar")[1])
            self.assertEqual(dsfcar.sha256(installed), m.manifest(key)["car"]["sha256"])
            with (self.game / car_manager.CARS_DIR / key / "car.sp").open("rb") as f:
                from dsfforza.formats.chnk import read_chunk

                self.assertEqual(car_package.car_id(f, read_chunk(f, 0).entries[0]), 1)
        folder = self.game / car_manager.CARS_DIR / a
        self.assertEqual(
            sorted(p.name for p in folder.iterdir()), ["badge.png", "car.json", "car.sp", "picture.dds", "plate.png"]
        )
        lua = (self.game / car_manager.LUA).read_text()
        self.assertIn('[3] = { host = 205, key = "forza.fh1.CAR_A_10", media = "CAR_A_10"', lua)
        self.assertIn("speed = 0.5, strength = 0.25, drift = 1 }", lua)
        self.assertEqual(m.verify(), [])

    def test_ids_are_kept(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        m.install(self.package("CAR_B_10"))
        m.install(self.package("CAR_A_10", version=2))  # upgrade: same ID
        self.assertEqual(m.state["cars"][a]["id"], 3)
        self.assertEqual(m.state["cars"][a]["version"], 2)
        with self.assertRaises(SystemExit):  # an older version
            m.install(self.package("CAR_A_10", version=1))
        m.install(self.package("CAR_A_10", version=1), force=True)
        m.set_enabled(a, enabled=False)
        self.assertNotIn(3, self.listed())
        self.assertNotIn("[3]", (self.game / car_manager.LUA).read_text())
        self.assertTrue((self.game / car_manager.CARS_DIR / a / "car.sp").exists())
        self.assertEqual(self.manager().state["cars"][a]["enabled"], False)  # the state is on disk
        m.set_enabled(a, enabled=True)
        self.assertIn(3, self.listed())
        m.install(self.package("CAR_A_10", version=3))
        self.assertTrue(m.state["cars"][a]["enabled"])

    def test_remove_keeps_the_id_reserved(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        m.remove(a)
        self.assertFalse((self.game / car_manager.CARS_DIR / a / "car.sp").exists())
        self.assertFalse((self.game / car_manager.CARS_DIR / a).exists())
        self.assertEqual(self.listed(), {})
        b = m.install(self.package("CAR_B_10"))
        self.assertEqual(m.state["cars"][b]["id"], 5)  # not 3: that is CAR_A_10's
        self.assertTrue(any("removed; ID reserved" in line for line in m.status()))
        self.assertEqual(m.state["cars"][m.install(self.package("CAR_A_10"))]["id"], 3)  # back on its own ID
        with self.assertRaises(SystemExit):
            m.remove("forza.fh1.NOT_THERE_10")

    def test_reserved_ids(self):
        m = self.manager()
        b = m.install(self.package("CAR_B_10"))
        self.assertEqual(m.state["cars"][b]["id"], 3)
        taken = m.taken()
        self.assertTrue({622, 623} <= taken and {1, 2, 3, 4, 62} <= taken)

    def test_verify(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        sp = self.game / car_manager.CARS_DIR / a / "car.sp"
        sp.write_bytes(sp.read_bytes() + b"x")
        self.assertTrue(any("changed" in p for p in m.verify()))
        sp.unlink()
        self.assertTrue(any("missing" in p for p in m.verify()))
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 3, 4, 62])  # another mod's archive took 3
        self.assertTrue(any("is in" in p for p in m.verify()))
        with self.assertRaises(SystemExit):
            m.install(self.package("CAR_A_10", version=2))

    def test_bad_package_refused(self):
        bad = self.tmp / "bad.dsfcar"
        bad.write_bytes(b"x")
        with self.assertRaises(ValueError):
            self.manager().install(bad)
        self.assertFalse((self.game / car_manager.CARS_DIR / car_manager.STATE).exists())

    def test_cli(self):
        pkg = self.package("CAR_A_10")
        car_manager.main(["--game", str(self.game), "install", str(pkg)])
        with self.assertRaises(SystemExit) as done:
            car_manager.main(["--game", str(self.game), "verify"])
        self.assertEqual(done.exception.code, 0)
        car_manager.main(["--game", str(self.game), "disable", "forza.fh1.CAR_A_10"])
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text())
        self.assertFalse(state["cars"]["forza.fh1.CAR_A_10"]["enabled"])
        # --game after the command, as the usage lines write it
        car_manager.main(["enable", "forza.fh1.CAR_A_10", "--game", str(self.game)])
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text())
        self.assertTrue(state["cars"]["forza.fh1.CAR_A_10"]["enabled"])

    def test_batch_install_orders_fh4_before_fh1_before_fm4_preserving_reservations(self):
        """Fresh batch installs allocate lower IDs to FH4, then FH1, then FM4, then other
        games (preserving relative order within each game), while existing reservations keep
        their IDs untouched."""

        def write_game_pkg(folder: Path, game: str, media: str, filename: str | None = None) -> Path:
            key = dsfcar.key_of(game, media)
            sp = car_sp(self.tmp / f"{game}_{media}.sp")
            m = manifest(key=key, version=1)
            m["source"] = {"pipeline": "test", "game": game, "media": media}
            images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
            return dsfcar.write(folder / (filename or f"{key}{dsfcar.SUFFIX}"), m, sp, images)

        # Pre-reserve an existing FM4 car on ID 3 (then remove it so ID 3 stays reserved).
        reserved_pkg = write_game_pkg(self.tmp, "FM4", "OLD_FM4_99")
        m = self.manager()
        old_key = m.install(reserved_pkg)
        self.assertEqual(m.state["ids"][old_key], 3)
        m.remove(old_key)

        folder = self.tmp / "mixed_pkgs"
        folder.mkdir()
        # Alphabetically forza.fh1.* sorts before forza.fh4.* and forza.fm4.*
        write_game_pkg(folder, "FM4", "OLD_FM4_99")
        write_game_pkg(folder, "FM4", "FM4_A_10")
        write_game_pkg(folder, "FM4", "FM4_B_10")
        write_game_pkg(folder, "FH1", "FH1_A_10")
        write_game_pkg(folder, "FH1", "FH1_B_10")
        write_game_pkg(folder, "FH4", "FH4_A_10")
        write_game_pkg(folder, "FH4", "FH4_B_10")
        write_game_pkg(folder, "OTHER", "OTH_A_10", filename="custom_other.dsfcar")

        car_manager.main(["--game", str(self.game), "install", str(folder)])
        state = self.state_on_disk()
        ids = state["ids"]
        # Existing reservation kept ID 3 untouched.
        self.assertEqual(ids["forza.fm4.OLD_FM4_99"], 3)
        # Newly allocated IDs (free after archive {1,2,4,62} and reserved {3}: 5, 6, 7, 8, 9, 10, 11)
        self.assertEqual(
            [
                ids["forza.fh4.FH4_A_10"],
                ids["forza.fh4.FH4_B_10"],
                ids["forza.fh1.FH1_A_10"],
                ids["forza.fh1.FH1_B_10"],
                ids["forza.fm4.FM4_A_10"],
                ids["forza.fm4.FM4_B_10"],
                ids["forza.other.OTH_A_10"],
            ],
            [5, 6, 7, 8, 9, 10, 11],
        )
        # Arbitrarily named FH4 package (not matching forza.<game>.*) still reads car.json.
        loose_fh4 = write_game_pkg(self.tmp, "FH4", "LOOSE_FH4_20", filename="zzz_renamed.dsfcar")
        loose_fm4 = write_game_pkg(self.tmp, "FM4", "LOOSE_FM4_20", filename="aaa_renamed.dsfcar")
        corrupt = self.tmp / "corrupt.dsfcar"
        corrupt.write_bytes(b"not a zip")
        self.assertEqual(
            car_manager.order_install_packages([corrupt, loose_fm4, loose_fh4]),
            [loose_fh4, loose_fm4, corrupt],
        )

    def test_install_from_a_folder(self):
        """A folder stands for every .dsfcar in it (install.ps1 passes the build's packages
        folder: a roster's paths don't fit on one Windows command line)."""
        folder = self.tmp / "packages"
        folder.mkdir()
        for c in "AB":
            pkg = self.package(f"CAR_{c}_10")
            pkg.rename(folder / pkg.name)
        (folder / "notes.txt").write_text("not a package")
        (folder / "old.dsfcar").mkdir()  # a folder named like a package is not one
        car_manager.main(["--game", str(self.game), "install", str(folder)])
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text())
        self.assertEqual(sorted(state["cars"]), ["forza.fh1.CAR_A_10", "forza.fh1.CAR_B_10"])
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(SystemExit):
            car_manager.main(["--game", str(self.game), "install", str(empty)])

    def test_lua_strings(self):
        self.assertEqual(car_manager._lua_string('a"b\\c'), '"a\\"b\\\\c"')
        self.assertEqual(car_manager._lua_string("x\r\ny\t1"), '"x\\013\\010y\\0091"')
        m = self.manager()
        pkg = self.package("CAR_A_10")
        m.install(pkg)
        lua = (self.game / car_manager.LUA).read_text()
        self.assertNotIn("\r", lua)

    def test_ported_lua_is_read_only_by_seed(self):
        """A merged install's ported.lua (an earlier release's) counts only when `seed` reads
        it: loading the manager neither records nor refuses its cars, and a state written while
        it was there (its "merged" key) loads as before."""
        ported = self.write_ported({7: "CAR_A_10"})
        m = self.manager()
        self.assertEqual(m.state["ids"], {})
        a = m.install(self.package("CAR_A_10"))  # not refused: install.ps1 removes the merged install first
        self.assertEqual(m.state["cars"][a]["id"], 3)
        ported.unlink()
        state = self.game / car_manager.CARS_DIR / car_manager.STATE
        old = json.loads(state.read_text())
        old["merged"] = {"forza.fh1.CAR_Z_10": 9}  # manager.json of the coexistence code
        old["ids"]["forza.fh1.CAR_Z_10"] = 9
        state.write_text(json.dumps(old))
        m = self.manager()
        self.assertNotIn("merged", m.state)
        self.assertEqual(m.state["ids"]["forza.fh1.CAR_Z_10"], 9)  # its ID stays reserved
        m.save()
        self.assertNotIn("merged", json.loads(state.read_text()))
        self.assertEqual(m.verify(), [])

    def test_case_folded_keys(self):
        m = self.manager()
        m.install(self.package("CAR_A_10"))
        with self.assertRaises(SystemExit):
            m.install(self.package("car_a_10"))
        self.assertEqual(len(m.state["cars"]), 1)

    def test_upgrade_failure_keeps_the_installed_package(self):
        from unittest import mock

        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        sp = self.game / car_manager.CARS_DIR / a / "car.sp"
        before = sp.read_bytes()
        state = json.loads(json.dumps(m.state))
        with (
            mock.patch.object(car_manager.Manager, "_stage", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            m.install(self.package("CAR_A_10", version=2))
        self.assertEqual(sp.read_bytes(), before)
        self.assertEqual(m.state, state)
        # A failure after the swap (writing the state) puts the old files and state back.
        real_save, calls = m.save, []

        def failing_save():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full")
            real_save()

        with mock.patch.object(m, "save", side_effect=failing_save), self.assertRaises(OSError):
            m.install(self.package("CAR_A_10", version=2))
        self.assertEqual(sp.read_bytes(), before)
        self.assertEqual(m.state["cars"][a]["version"], 1)
        self.assertEqual(
            sorted(p.name for p in (self.game / car_manager.CARS_DIR).iterdir()),
            sorted([a, car_manager.LIST, car_manager.STATE]),
        )
        self.assertEqual(m.verify(), [])
        # A new key whose install fails doesn't keep the ID it was about to get.
        with (
            mock.patch.object(car_manager.Manager, "_stage", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            m.install(self.package("CAR_B_10"))
        self.assertNotIn("forza.fh1.CAR_B_10", m.state["ids"])

        # #1074: if non-batch save() fails on a new key, the rollback save() must NOT persist
        # the failed car's allocated ID into manager.json on disk.
        calls_new: list[int] = []

        def failing_save_new():
            calls_new.append(1)
            if len(calls_new) == 1:
                raise OSError("disk full")
            real_save()

        with mock.patch.object(m, "save", side_effect=failing_save_new), self.assertRaises(OSError):
            m.install(self.package("CAR_B_10"))
        self.assertNotIn("forza.fh1.CAR_B_10", m.state["ids"])
        self.assertNotIn("forza.fh1.CAR_B_10", m.state["cars"])
        on_disk = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertNotIn("forza.fh1.CAR_B_10", on_disk["ids"])
        self.assertNotIn("forza.fh1.CAR_B_10", on_disk["cars"])
        self.assertEqual(m.verify(), [])

    def test_upgrade_retries_both_folder_moves(self):
        m = self.manager()
        key = m.install(self.package("CAR_A_10"))
        upgrade = self.package("CAR_A_10", version=2, car=2)
        replace = Path.replace
        attempts = {key: 0, key + ".new": 0}

        def busy(path, target):
            if path.name in attempts:
                attempts[path.name] += 1
                if path.name == key and attempts[key] == 1:
                    raise _windows_lock(32)
                if path.name != key and attempts[path.name] <= 2:
                    raise _windows_lock(5)
            return replace(path, target)

        with mock.patch.object(Path, "replace", busy), mock.patch.object(car_manager.time, "sleep") as sleep:
            m.install(upgrade)
        self.assertEqual(attempts, {key: 2, key + ".new": 3})
        self.assertEqual(sleep.call_args_list, [mock.call(0.05), mock.call(0.05), mock.call(0.1)])
        self.assertEqual(self.state_on_disk()["cars"][key]["version"], 2)
        self.assertEqual((m.cars_dir / key / dsfcar.CAR).read_bytes(), dsfcar.read(upgrade)[1])
        self.assertEqual(m.verify(), [])

    def test_persistent_folder_lock_rolls_back_parallel_batch(self):
        m = self.manager()
        key = m.install(self.package("CAR_A_10"))
        packages = [self.package("CAR_B_10"), self.package("CAR_A_10", version=2), self.package("CAR_C_10")]
        replace = Path.replace

        def snapshot():
            return {p: p.read_bytes() if p.is_file() else None for p in self.game.rglob("*")}

        before = snapshot()
        state = json.loads(json.dumps(m.state))
        for source in (key, f".stage-1-{key}.new"):
            attempts = []

            def busy(path, target, locked=source, calls=attempts):
                if path.name == locked:
                    calls.append(path)
                    raise _windows_lock(5)
                return replace(path, target)

            with (
                self.subTest(source=source),
                mock.patch.object(Path, "replace", busy),
                mock.patch.object(car_manager.time, "sleep") as sleep,
                self.assertRaises(PermissionError),
                m.batch(atomic=True),
            ):
                install_ops._install_packages_parallel(m, packages)
            self.assertEqual(len(attempts), 6)
            self.assertEqual(sleep.call_args_list, [mock.call(t) for t in (0.05, 0.1, 0.2, 0.4, 0.8)])
            self.assertEqual(snapshot(), before)
            self.assertEqual(m.state, state)
            self.assertEqual(m.verify(), [])

    def test_other_folder_errors_are_immediate(self):
        with mock.patch.object(car_manager.time, "sleep") as sleep, self.assertRaises(FileNotFoundError):
            car_manager._replace_folder(self.tmp / "missing", self.tmp / "new")
        sleep.assert_not_called()

    def test_install_scans_requirements_once_and_checks_the_staged_manifest(self):
        build = self.tmp / "build"
        packages = build / "packages"
        packages.mkdir(parents=True)
        cars = [{"game": "FH1", "media": media} for media in ("CAR_A_10", "CAR_B_10")]
        (build / "dngvehicles.json").write_text(json.dumps({"cars": cars}))
        for car in cars:
            name = car["media"]
            self.package(name).rename(packages / f"forza.fh1.{name}.dsfcar")
        (self.game / "Driver.exe").touch()
        plugin(build)
        opts = install_ops.InstallOptions(
            game=self.game, build=build, asi_path=build / car_manager.PLUGIN, skip_hook=True, check_running=False
        )
        with mock.patch.object(dsfcar, "requires_of", wraps=dsfcar.requires_of) as scan:
            install_ops.install_build(opts, log=self.lines.append)
        self.assertCountEqual(
            [call.args[0].resolve() for call in scan.call_args_list],
            [p.resolve() for p in packages.glob("*.dsfcar")],
        )
        self.assertEqual(self.manager().verify(), [])

        # A package whose requirements changed since preflight must still be refused.
        second = packages / "forza.fh1.CAR_B_10.dsfcar"
        data, sp, images = dsfcar.read(second)
        data["requires"].append("archive.roster_2k")
        dsfcar.write(second, data, sp, images)
        opts.force = True
        before = self.state_on_disk()
        with self.assertRaisesRegex(install_ops.InstallError, "archive.roster_2k"):
            install_ops.install_build(opts, log=self.lines.append)
        self.assertEqual(self.state_on_disk(), before)
        with (
            mock.patch.object(dsfcar, "requires_of", return_value={"archive.packages"}),
            self.assertRaisesRegex(install_ops.InstallError, "archive.roster_2k"),
        ):
            install_ops.install_build(opts, log=self.lines.append)
        self.assertEqual(self.manager().state["cars"], {})

    def test_failed_non_batch_remove_rolls_back_folder_and_state(self):
        """#1074: when non-batch remove() fails during save(), the set-aside folder and state
        are restored instead of leaving <key>.removed on disk while manager.json lists <key>."""
        from unittest import mock

        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        folder = self.game / car_manager.CARS_DIR / a
        before_sp = (folder / "car.sp").read_bytes()

        with mock.patch.object(m, "save", side_effect=OSError("save failed")), self.assertRaises(OSError):
            m.remove(a)

        self.assertTrue(folder.is_dir())
        self.assertFalse(folder.with_name(a + ".removed").exists())
        self.assertEqual((folder / "car.sp").read_bytes(), before_sp)
        self.assertIn(a, m.state["cars"])
        on_disk = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertIn(a, on_disk["cars"])
        self.assertEqual(m.verify(), [])

    def test_failed_standalone_toggle_is_not_saved_by_the_next_edit(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        before = self.state_on_disk()
        real_write = car_manager._write_text

        def fail_lua(path, text):
            if path == self.game / car_manager.LUA:
                raise OSError("cannot write packages.lua")
            real_write(path, text)

        with mock.patch.object(car_manager, "_write_text", fail_lua), self.assertRaisesRegex(OSError, "packages.lua"):
            m.set_enabled(a, enabled=False)

        self.assertEqual(self.state_on_disk(), before)
        self.assertEqual(m.state, before)
        m.set_enabled(b, enabled=False)
        self.assertTrue(self.state_on_disk()["cars"][a]["enabled"])
        self.assertEqual(set(self.listed()), {before["ids"][a]})

    def test_failed_standalone_reassign_is_not_saved_by_the_next_edit(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        before = self.state_on_disk()
        archive(m.archive, [1, 2, 3, 4, 62])  # another mod now owns A's ID
        with (
            mock.patch.object(car_manager, "_write_text", side_effect=OSError("save failed")),
            self.assertRaises(OSError),
        ):
            m.reassign(a)

        self.assertEqual(self.state_on_disk(), before)
        self.assertEqual(m.state, before)
        m.set_enabled(b, enabled=False)
        saved = self.state_on_disk()
        self.assertEqual(saved["ids"], before["ids"])
        self.assertEqual(saved["cars"][a], before["cars"][a])
        self.assertEqual(set(self.listed()), {before["ids"][a]})

    def test_failed_reassign_keeps_earlier_edits_in_default_batch(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        before = self.state_on_disk()
        archive(m.archive, [1, 2, 3, 4, 62])
        with (
            mock.patch.object(car_manager, "id_order", return_value=[]),
            self.assertRaisesRegex(SystemExit, "no free model ID"),
            m.batch(),
        ):
            m.set_enabled(b, enabled=False)
            self.assertEqual(self.state_on_disk(), before)
            m.reassign(a)

        saved = self.state_on_disk()
        self.assertEqual(saved["ids"], before["ids"])
        self.assertEqual(saved["cars"][a], before["cars"][a])
        self.assertFalse(saved["cars"][b]["enabled"])
        self.assertEqual(m.state, saved)

    def test_interrupted_swap_is_recovered(self):
        """A swap that stopped after the installed folder went to <key>.old: the next install
        puts it back before staging, so a failing one leaves the car installed."""
        from unittest import mock

        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        folder = self.game / car_manager.CARS_DIR / a
        before = (folder / "car.sp").read_bytes()
        folder.replace(folder.with_name(a + ".old"))
        with (
            mock.patch.object(car_manager.Manager, "_stage", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            m.install(self.package("CAR_A_10", version=2))
        self.assertEqual((folder / "car.sp").read_bytes(), before)
        self.assertFalse(folder.with_name(a + ".old").exists())
        self.assertEqual(m.verify(), [])

    def test_remove_of_a_folder_in_use_changes_nothing(self):
        """A folder that can't be moved (the game has a file in it open) stops remove and
        uninstall before the state changes."""
        from unittest import mock

        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        real = Path.replace

        def busy(path, target):
            if path.name == b:
                raise PermissionError("in use")
            return real(path, target)

        with mock.patch.object(Path, "replace", busy):
            with self.assertRaises(PermissionError):
                m.remove(b)
            self.assertIn(b, m.state["cars"])
            with self.assertRaises(PermissionError):
                m.uninstall()
        # The car whose folder moved is uninstalled; the busy one stays installed and listed.
        self.assertEqual(set(m.state["cars"]), {b})
        self.assertFalse((self.game / car_manager.CARS_DIR / a).exists())
        self.assertEqual(m.verify(), [])
        m.uninstall()
        self.assertEqual(sorted(p.name for p in (self.game / car_manager.CARS_DIR).iterdir()), [car_manager.STATE])

    def test_verify_compares_the_list(self):
        m = self.manager()
        m.install(self.package("CAR_A_10"))
        path = self.game / car_manager.CARS_DIR / car_manager.LIST
        good = path.read_text()
        path.write_text(good.replace("CAR_A_10", "OTHER"))
        self.assertTrue(any("ID 3 lists" in p for p in m.verify()))
        path.write_text(good + "9 dsfcars\\cars\\stray.sp\n")
        self.assertTrue(any("ID 9 lists" in p for p in m.verify()))
        path.write_text(good)
        self.assertEqual(m.verify(), [])

    def test_batch_generates_the_gui_once(self):
        """Installing, disabling or removing several cars makes the GUI copies once (each
        is a rewrite of gui.sp), after the last change, and also when one fails."""
        from unittest import mock

        pkgs = [str(self.package(f"CAR_{c}_10")) for c in "ABC"]
        with mock.patch.object(car_manager.Manager, "generate_gui") as gen:
            car_manager.main(["--game", str(self.game), "install", *pkgs])
            self.assertEqual(gen.call_count, 1)
            self.assertEqual([i for i, _ in gen.call_args.args[0]], [3, 5, 6])
            car_manager.main(["--game", str(self.game), "disable", "forza.fh1.CAR_A_10", "forza.fh1.CAR_B_10"])
            self.assertEqual(gen.call_count, 2)
            self.assertEqual([i for i, _ in gen.call_args.args[0]], [6])
            bad = self.tmp / "bad.dsfcar"
            bad.write_bytes(b"x")
            with self.assertRaises(ValueError):
                car_manager.main(["--game", str(self.game), "install", pkgs[0], str(bad)])
            self.assertEqual(gen.call_count, 3)  # still made once, for what was saved

    def test_uninstall_keeps_the_ids(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        (self.game / "dsfcars" / "generated").mkdir(parents=True)
        (self.game / "dsfcars" / "generated" / "gui.sp").write_bytes(b"x")
        car_manager.main(["--game", str(self.game), "uninstall"])
        cars = self.game / car_manager.CARS_DIR
        self.assertEqual(sorted(p.name for p in cars.iterdir()), [car_manager.STATE])
        self.assertFalse((self.game / "dsfcars" / "generated").exists())
        self.assertFalse((self.game / car_manager.LUA).exists())
        # A later install: the same IDs, so the save's flags are still each car's.
        m = self.manager()
        self.assertEqual(m.state["cars"], {})
        m.install(self.package("CAR_B_10"))
        m.install(self.package("CAR_A_10"))
        self.assertEqual((m.state["cars"][a]["id"], m.state["cars"][b]["id"]), (3, 5))
        car_manager.main(["--game", str(self.game), "uninstall", "--forget-ids"])
        self.assertFalse((self.game / "dsfcars").exists())  # nothing of ours left

    def write_ported(self, cars: dict[int, str]) -> Path:
        """A merged install's ported.lua (port_car.lua_snippet's rows)."""
        ported = self.game / car_manager.PORTED
        ported.parent.mkdir(parents=True, exist_ok=True)
        row = '\t\t[{i}] = {{ host = 205, media = "{m}", name = "A", make = "A", model = "A", year = "", game = "FH1" }},\n'
        rows = "".join(row.format(i=i, m=m) for i, m in cars.items())
        ported.write_text("local ported = {\n\tcars = {\n" + rows + "\t},\n}\n")
        return ported

    def test_seed_carries_a_merged_install_over(self):
        ported = self.write_ported({40: "CAR_A_10", 3: "CAR_C_10"})
        car_manager.main(["--game", str(self.game), "seed"])
        ported.unlink()  # the merged install is uninstalled
        m = self.manager()
        self.assertEqual(m.state["ids"], {"forza.fh1.CAR_A_10": 40, "forza.fh1.CAR_C_10": 3})
        a = m.install(self.package("CAR_A_10"))
        self.assertEqual(m.state["cars"][a]["id"], 40)  # the merged car's ID, so its save flags
        b = m.install(self.package("CAR_B_10"))
        self.assertEqual(m.state["cars"][b]["id"], 5)  # 3 is CAR_C_10's, 4 the archive's
        self.assertEqual(m.state["cars"][m.install(self.package("CAR_C_10"))]["id"], 3)

    def test_seed_keeps_the_ids_the_map_has(self):
        """A car the map already has (installed as a package, then a merged install over it)
        keeps the map's ID: seeding again or later changes nothing."""
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        self.write_ported({40: "CAR_A_10", 41: "CAR_B_10"})
        self.assertEqual(self.manager().seed(), 2)
        m = self.manager()
        self.assertEqual(m.state["ids"], {a: 3, "forza.fh1.CAR_B_10": 41})
        self.assertEqual(m.seed(), 2)
        self.assertEqual(self.manager().state["ids"], {a: 3, "forza.fh1.CAR_B_10": 41})

    def test_reassign_after_another_archive_takes_an_id(self):
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        sp = self.game / car_manager.CARS_DIR / a / "car.sp"
        before = sp.read_bytes()
        with self.assertRaises(SystemExit):  # no clash: nothing to do
            m.reassign(a)
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 3, 4, 62])  # another mod's archive has 3
        m = self.manager()
        self.assertTrue(m.verify())
        car_manager.main(["--game", str(self.game), "reassign", a])
        m = self.manager()
        self.assertEqual(m.state["cars"][a]["id"], 5)
        self.assertEqual(m.verify(), [])
        self.assertEqual(sp.read_bytes(), before)  # only the list changes; the plugin writes 5 in memory
        self.assertEqual(self.listed(), {5: rf"dsfcars\cars\{a}\car.sp"})

    def test_two_packages_with_one_builder_id(self):
        """Packages from different builds can hold the same model ID: each is installed as it
        is, under its own ID (the plugin writes that one into the data it serves)."""
        m = self.manager()
        a = m.install(self.package("CAR_A_10", car=7))
        b = m.install(self.package("CAR_B_10", car=7))
        self.assertEqual((m.state["cars"][a]["id"], m.state["cars"][b]["id"]), (3, 5))
        self.assertEqual(sorted(self.listed()), [3, 5])
        self.assertEqual(m.verify(), [])

    def test_a_car_sp_patched_by_an_earlier_manager_still_verifies(self):
        """Installs from before the plugin wrote the ID in memory hold car.sp with the car's ID
        written in (state sha256 = that file's): verify takes it, and any other bytes not."""
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        sp = self.game / car_manager.CARS_DIR / a / "car.sp"
        patched = car_sp(self.tmp / "patched.sp", car=m.state["cars"][a]["id"])
        sp.write_bytes(patched)
        self.assertTrue(any("not the package's car.sp" in p for p in m.verify()))
        m.state["cars"][a]["sha256"] = dsfcar.sha256(patched)
        m.save()
        m = self.manager()
        self.assertEqual(m.verify(), [])
        sp.write_bytes(patched + b"x")
        self.assertTrue(any("not the package's car.sp" in p for p in m.verify()))

    def test_plugin_capabilities(self):
        self.assertEqual(car_manager.plugin_capabilities(self.game / car_manager.PLUGIN), car_manager.MANAGER_NEEDS)
        plugin(self.game, None)
        self.assertEqual(car_manager.plugin_capabilities(self.game / car_manager.PLUGIN), set())
        self.assertIsNone(car_manager.plugin_capabilities(self.tmp / "none" / "dsfcars.asi"))

    def test_marker_matches_the_plugin_source(self):
        """The marker and names the manager reads are the ones patch.h defines, and the plugin
        has every capability a package may ask for."""
        import re

        from dsfforza import REPO

        header = (REPO / "tools" / "asi" / "src" / "patch.h").read_text(encoding="utf-8")
        marker = re.search(r'#define DSF_CAPABILITIES_MARKER "([^"]*)"', header).group(1)
        names = set(re.search(r'#define DSF_CAPABILITIES "([^"]*)"', header).group(1).split())
        self.assertEqual(marker.encode(), car_manager.CAPABILITIES_MARKER)
        self.assertTrue(names >= car_manager.MANAGER_NEEDS)
        self.assertEqual(dsfcar.CAPABILITIES, names)

    def test_a_missing_or_older_plugin_is_refused_before_anything_is_written(self):
        """A plugin from before archive.ids serves car.sp's builder ID under the listed one:
        install, enable and reassign refuse, and nothing is written."""
        pkg = self.package("CAR_A_10")
        cars = self.game / car_manager.CARS_DIR
        for caps, words in ((False, "isn't there"), (None, "is older"), ("archive.packages", "is older")):
            with self.subTest(caps=caps):
                if caps is False:
                    (self.game / car_manager.PLUGIN).unlink(missing_ok=True)
                else:
                    plugin(self.game, caps)
                with self.assertRaises(SystemExit) as refused:
                    car_manager.main(["--game", str(self.game), "install", str(pkg)])
                self.assertIn(words, str(refused.exception))
                self.assertIn("install.ps1", str(refused.exception))
                self.assertIn("archive.ids", str(refused.exception))
                self.assertFalse(cars.exists())
        # Installed with a current plugin, then the plugin goes back to an older one.
        plugin(self.game)
        a = self.manager().install(pkg)
        self.manager().set_enabled(a, enabled=False)
        before = {p.name: p.read_bytes() for p in cars.iterdir() if p.is_file()}
        plugin(self.game, None)
        with self.assertRaises(SystemExit):
            car_manager.main(["--game", str(self.game), "enable", a])
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 3, 4, 62])  # another archive takes 3
        with self.assertRaises(SystemExit):
            car_manager.main(["--game", str(self.game), "reassign", a])
        self.assertEqual({p.name: p.read_bytes() for p in cars.iterdir() if p.is_file()}, before)
        # Disabling and removing list no car, so an older plugin doesn't stop them.
        car_manager.main(["--game", str(self.game), "disable", a])
        car_manager.main(["--game", str(self.game), "remove", a])
        self.assertEqual(self.listed(), {})

    def test_missing_vehiclestats_is_refused_before_anything_is_written(self):
        """With the game's GUI files there but no decompiled vanilla vehicleStats (issue #544),
        install and enable refuse and write nothing; without GUI files there is nothing to make."""
        from unittest import mock

        from dsfforza.game import gui_assets

        pkg = self.package("CAR_A_10")
        cars = self.game / car_manager.CARS_DIR
        a = self.manager().install(pkg)  # no GUI files in the fake game: no check
        self.manager().set_enabled(a, enabled=False)
        before = {p.name: p.read_bytes() for p in cars.iterdir() if p.is_file()}
        for rel in ("Install/gui.sp", "media/Fonts.fchunk"):
            (self.game / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.game / rel).write_bytes(b"x")
        with mock.patch.object(gui_assets, "VEHICLE_STATS_LUA", self.tmp / "missing.lua"):
            for argv in (["install", str(self.package("CAR_B_11"))], ["enable", a]):
                with self.subTest(argv=argv[0]), self.assertRaises(SystemExit) as refused:
                    car_manager.main(["--game", str(self.game), *argv])
                self.assertIn("game_data prepare", str(refused.exception))
        self.assertEqual({p.name: p.read_bytes() for p in cars.iterdir() if p.is_file()}, before)
        self.assertFalse((self.game / "dsfcars" / "generated").exists())

    def test_check_plugin_command(self):
        """install.ps1's preflight: a plugin file is checked against a build's packages without
        reading or writing the manager's state."""
        folder = self.tmp / "packages"
        folder.mkdir()
        self.package("CAR_A_10").rename(folder / "forza.fh1.CAR_A_10.dsfcar")
        good = self.game / car_manager.PLUGIN
        car_manager.main(["--game", str(self.game), "check-plugin", "--plugin", str(good), str(folder)])
        older = self.tmp / "older.asi"
        older.write_bytes(b"MZ no marker")
        for plugin_file in (older, self.tmp / "none.asi"):
            with self.assertRaises(SystemExit):
                car_manager.main(["--game", str(self.game), "check-plugin", "--plugin", str(plugin_file), str(folder)])
        self.assertFalse((self.game / car_manager.CARS_DIR).exists())

    def test_a_plugin_from_before_the_rename_is_named_as_such(self):
        """A dsfforza.asi (its marker is DSFFORZA-CAPABILITIES) reads dsfforza\\cars\\: refused
        with that reason, whatever it lists."""
        old = self.tmp / "dsfforza.asi"
        old.write_bytes(
            b"MZ\0" + car_manager.LEGACY_CAPABILITIES_MARKER + b"archive.packages archive.ids lua.packages\0"
        )
        with self.assertRaises(SystemExit) as refused:
            car_manager.check_plugin(old, [], "check-plugin")
        self.assertIn("before the rename to dsfcars", str(refused.exception))

    def test_an_install_of_the_old_names_is_refused(self):
        """Pointed at an install from before the rename (any of its parts), every command but
        check-plugin stops, names install.ps1 -Migrate and writes nothing."""
        for part in car_manager.LEGACY_PARTS:
            with self.subTest(part=str(part)):
                path = self.game / part
                if part.suffix:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"old")
                else:
                    path.mkdir(parents=True)
                before = sorted(p for p in self.game.rglob("*"))
                for command in (["status"], ["verify"], ["install", str(self.package("CAR_A_10"))], ["seed"]):
                    with self.assertRaises(SystemExit) as refused:
                        car_manager.main(["--game", str(self.game), *command])
                    self.assertIn("-Migrate", str(refused.exception))
                self.assertEqual(sorted(p for p in self.game.rglob("*")), before)
                self.assertEqual(car_manager.old_layout(self.game), [part])
                if part.suffix:
                    path.unlink()
                else:
                    path.rmdir()

    def test_a_package_asks_for_what_the_plugin_lacks(self):
        """A package's own `requires` is checked too (here a plugin that lists only
        archive.ids, so a package asking for archive.packages is refused)."""
        plugin(self.game, "archive.ids")
        with self.assertRaises(SystemExit) as refused:
            self.manager().install(self.package("CAR_A_10"))
        self.assertIn("archive.packages", str(refused.exception))

    def state_on_disk(self) -> dict:
        return json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text())

    def test_state_keeps_what_the_manager_owns(self):
        """The state holds ID, version, enabled and car.sp's checksum per car; the manifest
        is the car's car.json, read where it is needed (packages.lua, status, verify)."""
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        state = self.state_on_disk()
        self.assertEqual(state["format"], 2)
        self.assertEqual(set(state["cars"][a]), {"id", "version", "enabled", "sha256"})
        folder = self.game / car_manager.CARS_DIR / a
        self.assertEqual(self.manager().manifest(a), json.loads((folder / "car.json").read_text()))
        self.assertIn("Test Car (2010)", self.manager().status()[0])
        # car.json gone: the car is left out of the outputs, and verify says why.
        (folder / "car.json").unlink()
        m = self.manager()
        m.save()
        self.assertEqual(self.listed(), {})
        self.assertNotIn("[3]", (self.game / car_manager.LUA).read_text())
        self.assertTrue(any("car.json is missing" in p for p in m.verify()))
        self.assertIn("(no car.json)", m.status()[0])
        m.install(self.package("CAR_A_10", version=2))  # installing it again puts it back
        self.assertEqual(self.listed(), {3: rf"dsfcars\cars\{a}\car.sp"})
        self.assertEqual(m.verify(), [])

    def test_format_1_state_is_upgraded_in_place(self):
        """A format-1 state (each car's manifest in it) loads as format 2 and is written back:
        the outputs stay the same, a car.json missing from a car's folder is written from the
        state's copy, and a patched car.sp (format 1's installs) still verifies."""
        m = self.manager()
        a = m.install(self.package("CAR_A_10"))
        b = m.install(self.package("CAR_B_10"))
        m.set_enabled(b, enabled=False)
        lua, listed = (self.game / car_manager.LUA).read_text(), self.listed()
        # The state as format 1 wrote it: the manifests in it, car.sp with the ID written in.
        state = self.state_on_disk()
        state["format"] = 1
        for key in (a, b):
            folder = self.game / car_manager.CARS_DIR / key
            state["cars"][key]["manifest"] = json.loads((folder / "car.json").read_text())
            patched = car_sp(self.tmp / f"{key}.sp", car=state["cars"][key]["id"])
            (folder / "car.sp").write_bytes(patched)
            state["cars"][key]["sha256"] = dsfcar.sha256(patched)
        manifest_b = (self.game / car_manager.CARS_DIR / b / "car.json").read_text()
        (self.game / car_manager.CARS_DIR / b / "car.json").unlink()
        (self.game / car_manager.CARS_DIR / car_manager.STATE).write_text(json.dumps(state))
        m = self.manager()
        self.assertTrue(any("state format 1 -> 2" in line for line in self.lines))
        on_disk = self.state_on_disk()
        self.assertEqual(on_disk["format"], 2)
        self.assertEqual(on_disk["ids"], state["ids"])
        for key in (a, b):
            expected = {k: state["cars"][key][k] for k in ("id", "version", "enabled", "sha256")}
            self.assertEqual(on_disk["cars"][key], expected)
        self.assertEqual(
            json.loads((self.game / car_manager.CARS_DIR / b / "car.json").read_text()), json.loads(manifest_b)
        )
        self.assertEqual(m.verify(), [])
        m.save()
        self.assertEqual(((self.game / car_manager.LUA).read_text(), self.listed()), (lua, listed))
        m.set_enabled(b, enabled=True)  # and it goes on working
        self.assertEqual(sorted(self.listed()), [3, 5])

    def test_unknown_state_format_refused(self):
        self.manager().install(self.package("CAR_A_10"))
        path = self.game / car_manager.CARS_DIR / car_manager.STATE
        state = json.loads(path.read_text())
        state["format"] = 3
        path.write_text(json.dumps(state))
        with self.assertRaises(SystemExit):
            self.manager()

    def test_builder_version_exposed_in_status_and_json(self):
        """Installed cars expose source.builder from car.json (None for legacy packages),
        without changing manager.json format 2."""
        import contextlib
        import io

        m = self.manager()
        a = m.install(self.package("CAR_A_10", builder="release v0.3.2"))
        b = m.install(self.package("CAR_B_10"))  # legacy package without source.builder
        c = m.install(self.package("CAR_C_10", builder="git 0123456789abcdef0123456789abcdef01234567+dirty"))
        m.remove(c)
        # Reload from disk to confirm builder is read from car.json, while manager.json stays format 2.
        state = self.state_on_disk()
        self.assertEqual(state["format"], 2)
        self.assertEqual(set(state["cars"][a]), {"id", "version", "enabled", "sha256"})
        m = self.manager()
        self.assertEqual(m.builder(a), "release v0.3.2")
        self.assertIsNone(m.builder(b))
        self.assertIsNone(m.builder(c))
        lines = m.status()
        self.assertIn("[release v0.3.2]", lines[0])
        self.assertNotIn("[", lines[1])
        self.assertIn("removed; ID reserved", lines[2])
        data = m.status_data()
        self.assertEqual([row["key"] for row in data["cars"]], [a, b])
        self.assertEqual(data["cars"][0]["builder"], "release v0.3.2")
        self.assertIsNone(data["cars"][1]["builder"])
        self.assertEqual(data["removed"], [{"key": c, "id": 6}])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            car_manager.main(["--game", str(self.game), "status", "--json"])
        self.assertEqual(json.loads(buf.getvalue()), data)

    def test_upgrade_same_version_when_sp_or_builder_changes(self):
        """Reinstalling at the same integer version=1 upgrades cleanly when car.sp SHA-256 or
        source.builder changes, keeping the ID and enabled state and rolling back on error."""
        from unittest import mock

        m = self.manager()
        a = m.install(self.package("CAR_A_10", version=1))  # legacy (no builder)
        self.assertIsNone(m.builder(a))
        m.set_enabled(a, enabled=False)
        old_id = m.state["cars"][a]["id"]
        old_sha = m.state["cars"][a]["sha256"]
        # Legacy -> v0.3.1 with different car.sp bytes, still version=1, no --force needed.
        pkg1 = self.package("CAR_A_10", version=1, builder="release v0.3.1", nonr_pad=16, tag="-r1")
        m.install(pkg1)
        self.assertEqual(m.state["cars"][a]["id"], old_id)
        self.assertFalse(m.state["cars"][a]["enabled"])
        self.assertNotEqual(m.state["cars"][a]["sha256"], old_sha)
        self.assertEqual(m.builder(a), "release v0.3.1")
        self.assertEqual(m.verify(), [])
        # v0.3.1 -> v0.3.2 with same car.sp bytes, still version=1.
        pkg2 = self.package("CAR_A_10", version=1, builder="release v0.3.2", nonr_pad=16, tag="-r2")
        m.install(pkg2)
        self.assertEqual(m.state["cars"][a]["id"], old_id)
        self.assertFalse(m.state["cars"][a]["enabled"])
        self.assertEqual(m.builder(a), "release v0.3.2")
        self.assertTrue(any("release v0.3.1 -> release v0.3.2" in line for line in self.lines))
        self.assertEqual(m.verify(), [])
        # Failed same-version upgrade rolls back car.json and builder.
        pkg3 = self.package("CAR_A_10", version=1, builder="release v0.3.3", nonr_pad=32, tag="-r3")
        real_save, calls = m.save, []

        def failing_save():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full")
            real_save()

        with mock.patch.object(m, "save", side_effect=failing_save), self.assertRaises(OSError):
            m.install(pkg3)
        self.assertEqual(m.builder(a), "release v0.3.2")
        self.assertEqual(m.verify(), [])

    def test_gui_short_builder_and_column(self):
        from dsfforza.build import car_manager_gui

        self.assertEqual(car_manager_gui._short_builder(None), "")
        self.assertEqual(car_manager_gui._short_builder("release v0.3.2"), "release v0.3.2")
        self.assertEqual(
            car_manager_gui._short_builder("git 0123456789abcdef0123456789abcdef01234567"),
            "git 0123456789",
        )
        self.assertEqual(
            car_manager_gui._short_builder("git 0123456789abcdef0123456789abcdef01234567+dirty"),
            "git 0123456789+dirty",
        )
        import tkinter as tk

        m = self.manager()
        a = m.install(self.package("CAR_A_10", builder="release v0.3.2"))
        b = m.install(self.package("CAR_B_10"))
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display for Tk: {e}")
        try:
            root.withdraw()
            app = car_manager_gui.App(root, m)
            self.assertEqual(app.tree.item(a, "values")[-1], "release v0.3.2")
            self.assertEqual(app.tree.item(b, "values")[-1], "")
        finally:
            root.destroy()

    def uid_package(
        self,
        media: str,
        *,
        version: int = 1,
        car: int = 1,
        host: int = 205,
        v0_resources: dict[str, list[bytes]] | None = None,
        v0_parts: list[bytes] | None = None,
        v1_resources: dict[str, list[bytes]] | None = None,
        v1_parts: list[bytes] | None = None,
        v2_resources: dict[str, list[bytes]] | None = None,
        v2_parts: list[bytes] | None = None,
        sbak: bytes | None = None,
        tag: str = "",
    ) -> Path:
        sp = _car_sp_with_uids(
            self.tmp / f"{media}-v{version}{tag}.sp",
            car=car,
            host=host,
            v0_resources=v0_resources,
            v0_parts=v0_parts,
            v1_resources=v1_resources,
            v1_parts=v1_parts,
            v2_resources=v2_resources,
            v2_parts=v2_parts,
            sbak=sbak,
        )
        m = manifest(key=f"forza.fh1.{media}", version=version)
        m["car"].update(model_id=car, host=host)
        m["source"] = {"pipeline": "test", "game": "FH1", "media": media}
        images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
        return dsfcar.write(self.tmp / f"{media}-v{version}{tag}.dsfcar", m, sp, images)

    def test_sp_uids_and_archive_uids_extract_all_resource_and_part_types(self):
        u_sbmc, u_texc, u_maco, u_vxck, u_ixck = (_uid(i) for i in range(1, 6))
        u_part0, u_part1, u_v2 = _uid(10), _uid(11), _uid(12)
        sp_path = self.tmp / "all_types.sp"
        sp_bytes = _car_sp_with_uids(
            sp_path,
            v0_resources={
                "SBMC": [u_sbmc],
                "TEXC": [u_texc],
                "MACO": [u_maco],
                "VXCK": [u_vxck],
                "IXCK": [u_ixck],
            },
            v0_parts=[u_part0],
            v1_parts=[u_part1],
            v2_resources={"TEXC": [u_v2]},
        )
        expected = frozenset({u_sbmc, u_texc, u_maco, u_vxck, u_ixck, u_part0, u_part1, u_v2})
        self.assertEqual(car_manager.sp_uids(sp_bytes), expected)
        self.assertEqual(car_manager.sp_uids(sp_path), expected)
        # Parity with clone_vehicle.defined_uids + clone_vehicle.part_uids.
        from dsfforza.formats.chnk import read_chunk

        with sp_path.open("rb") as stream:
            root = read_chunk(stream, 0)
            from_clone = {
                u
                for e in root.entries
                if e.tag == "VEHC"
                for u in clone_vehicle.defined_uids(stream, e) + clone_vehicle.part_uids(stream, e)
            }
        self.assertEqual(car_manager.sp_uids(sp_path), frozenset(from_clone))
        arch_path = self.tmp / "arch_uids.sp"
        archive(arch_path, [1], vehcs=[({"TEXC": [u_texc], "SBMC": [u_sbmc]}, [u_part0])])
        self.assertEqual(car_manager.archive_uids(arch_path), frozenset({u_texc, u_sbmc, u_part0}))

    def test_batch_updates_owner_indexes_without_rescanning_earlier_cars(self):
        m = self.manager()
        bank = _synthetic_sbak(11, 12, name="dsfforza_fh1_TEST")
        a = self.uid_package("CAR_A_10", v0_parts=[_uid(11)], sbak=bank)
        b = self.uid_package("CAR_B_10", v0_parts=[_uid(21)], sbak=_synthetic_sbak(21, 22, name="dsfforza_fh1_B"))
        with (
            mock.patch.object(m, "car_uids", wraps=m.car_uids) as read_uids,
            mock.patch.object(m, "car_sound_ids", wraps=m.car_sound_ids) as read_sounds,
            m.batch(atomic=True),
        ):
            install_ops._install_packages_parallel(m, [a, b])
            with self.assertRaisesRegex(SystemExit, "UID clash.*CAR_A_10"):
                m.install(self.uid_package("CAR_C_10", v0_parts=[_uid(11)]))
            with self.assertRaisesRegex(SystemExit, "sound ID clash.*CAR_A_10"):
                m.install(self.uid_package("CAR_D_10", sbak=bank))
            read_uids.assert_not_called()
            read_sounds.assert_not_called()
        self.assertEqual(m.verify(), [])

    def test_install_refuses_package_to_package_uid_clashes(self):
        u_tex, u_sub, u_part, u_other = _uid(101), _uid(102), _uid(103), _uid(104)
        m = self.manager()
        a = m.install(
            self.uid_package(
                "CAR_A_10",
                v0_resources={"TEXC": [u_tex], "SBMC": [u_sub]},
                v1_parts=[u_part],
            )
        )
        state_before = json.loads(json.dumps(m.state))
        # Clashing texture UID is refused even with force=True, naming both keys and the UID.
        pkg_tex = self.uid_package("CAR_B_10", v0_resources={"TEXC": [u_tex]})
        for force in (False, True):
            with self.subTest(force=force), self.assertRaises(SystemExit) as refused:
                m.install(pkg_tex, force=force)
            msg = str(refused.exception)
            self.assertIn("forza.fh1.CAR_B_10", msg)
            self.assertIn(a, msg)
            self.assertIn(u_tex.hex(), msg)
            self.assertNotIn("forza.fh1.CAR_B_10", m.state["ids"])
            self.assertEqual(m.state, state_before)
        # Clashing MODL part UID (in interior VEHC 1) is refused.
        pkg_part = self.uid_package("CAR_C_10", v1_parts=[u_part])
        with self.assertRaises(SystemExit) as refused:
            m.install(pkg_part)
        self.assertIn(a, str(refused.exception))
        self.assertIn(u_part.hex(), str(refused.exception))
        # Disabled packages still protect their UIDs so re-enabling cannot break the game.
        m.set_enabled(a, enabled=False)
        pkg_sub = self.uid_package("CAR_D_10", v0_resources={"SBMC": [u_sub]})
        with self.assertRaises(SystemExit) as refused:
            m.install(pkg_sub)
        self.assertIn(a, str(refused.exception))
        self.assertIn(u_sub.hex(), str(refused.exception))
        # Disjoint UIDs install cleanly.
        e = m.install(self.uid_package("CAR_E_10", v0_resources={"TEXC": [u_other]}))
        self.assertIn(e, m.state["cars"])
        self.assertEqual(m.verify(), [])

    def test_install_refuses_base_archive_uid_clash(self):
        u_arch_res, u_arch_part, u_free = _uid(201), _uid(202), _uid(203)
        archive(
            self.game / "Install" / "dngvehicles.sp",
            [1, 2, 4, 62],
            vehcs=[({"MACO": [u_arch_res]}, [u_arch_part])],
        )
        m = self.manager()
        for media, kwargs, bad_uid in (
            ("CAR_RES_10", {"v0_resources": {"MACO": [u_arch_res]}}, u_arch_res),
            ("CAR_PRT_10", {"v0_parts": [u_arch_part]}, u_arch_part),
        ):
            pkg = self.uid_package(media, **kwargs)
            with self.subTest(media=media), self.assertRaises(SystemExit) as refused:
                m.install(pkg, force=True)
            msg = str(refused.exception)
            self.assertIn("dngvehicles.sp", msg)
            self.assertIn(bad_uid.hex(), msg)
            self.assertNotIn(f"forza.fh1.{media}", m.state["ids"])
            self.assertEqual(m.state["cars"], {})
        ok = m.install(self.uid_package("CAR_OK_10", v0_resources={"TEXC": [u_free]}))
        self.assertIn(ok, m.state["cars"])
        self.assertEqual(m.verify(), [])

    def test_same_key_upgrade_allowed_and_retired_uids_released(self):
        u1, u2, u3, u4 = (_uid(300 + i) for i in range(4))
        m = self.manager()
        a = m.install(self.uid_package("CAR_A_10", version=1, v0_resources={"TEXC": [u1]}, v0_parts=[u2]))
        b = m.install(self.uid_package("CAR_B_10", version=1, v0_resources={"TEXC": [u3]}))
        # Upgrading A with the same UIDs must NOT clash with its own previous install.
        m.install(self.uid_package("CAR_A_10", version=2, v0_resources={"TEXC": [u1]}, v0_parts=[u2]))
        self.assertEqual(m.state["cars"][a]["version"], 2)
        self.assertEqual(m.verify(), [])
        # Upgrading A to a version whose UIDs clash with B is refused and leaves A at v2 intact.
        with self.assertRaises(SystemExit) as refused:
            m.install(self.uid_package("CAR_A_10", version=3, v0_resources={"TEXC": [u1, u3]}))
        self.assertIn(b, str(refused.exception))
        self.assertIn(u3.hex(), str(refused.exception))
        self.assertEqual(m.state["cars"][a]["version"], 2)
        self.assertEqual(m.verify(), [])
        # Upgrading A to fresh UIDs {u4} releases {u1, u2} so another car can use them.
        m.install(self.uid_package("CAR_A_10", version=4, v0_resources={"TEXC": [u4]}))
        c = m.install(self.uid_package("CAR_C_10", version=1, v0_resources={"TEXC": [u1]}, v0_parts=[u2]))
        self.assertIn(c, m.state["cars"])
        self.assertEqual(m.verify(), [])

    def test_remove_and_uninstall_release_uids(self):
        u1, u2 = _uid(401), _uid(402)
        m = self.manager()
        a = m.install(self.uid_package("CAR_A_10", v0_resources={"TEXC": [u1]}, v0_parts=[u2]))
        pkg_b = self.uid_package("CAR_B_10", v0_resources={"TEXC": [u1]})
        with self.assertRaises(SystemExit):
            m.install(pkg_b)
        m.remove(a)
        self.assertNotIn("uids", self.state_on_disk())
        b = m.install(pkg_b)
        self.assertEqual(m.state["cars"][b]["id"], 5)  # 3 stays reserved for removed CAR_A_10
        self.assertEqual(m.verify(), [])
        m.uninstall()
        self.assertNotIn("uids", self.state_on_disk())
        # Reload and reinstall with the same UIDs.
        m2 = self.manager()
        m2.install(self.uid_package("CAR_C_10", v0_resources={"TEXC": [u1]}))
        self.assertEqual(m2.verify(), [])

    def test_verify_detects_archive_change_and_replaced_sp_clashes(self):
        u1, u2 = _uid(501), _uid(502)
        arch_path = self.game / "Install" / "dngvehicles.sp"
        m = self.manager()
        a = m.install(self.uid_package("CAR_A_10", v0_resources={"TEXC": [u1]}))
        b = m.install(self.uid_package("CAR_B_10", v0_resources={"TEXC": [u2]}))
        self.assertEqual(m.verify(), [])
        # Base archive changes after install to define u1.
        old_mtime = arch_path.stat().st_mtime_ns
        archive(arch_path, [1, 2, 4, 62], vehcs=[({"TEXC": [u1]}, None)])
        os.utime(arch_path, ns=(old_mtime + 2_000_000_000, old_mtime + 2_000_000_000))
        problems = m.verify()
        self.assertTrue(any(a in p and "dngvehicles.sp" in p and u1.hex() in p for p in problems), problems)
        with self.assertRaises(SystemExit) as done:
            car_manager.main(["--game", str(self.game), "verify"])
        self.assertEqual(done.exception.code, 1)
        # Restore clean archive.
        archive(arch_path, [1, 2, 4, 62])
        os.utime(arch_path, ns=(old_mtime + 4_000_000_000, old_mtime + 4_000_000_000))
        self.assertEqual(m.verify(), [])
        # Manually replace B's car.sp on disk with one that defines A's UID u1.
        bad_sp = _car_sp_with_uids(self.tmp / "manual_clash.sp", v0_resources={"TEXC": [u1]})
        (self.game / car_manager.CARS_DIR / b / "car.sp").write_bytes(bad_sp)
        problems = m.verify()
        self.assertTrue(any(b in p and "changed" in p for p in problems), problems)
        self.assertTrue(any(a in p and b in p and u1.hex() in p for p in problems), problems)

    def test_uid_caches_avoid_rereading_archive_and_other_packages(self):
        u_arch, u1, u2 = _uid(601), _uid(602), _uid(603)
        arch_path = self.game / "Install" / "dngvehicles.sp"
        archive(arch_path, [1, 2, 4, 62], vehcs=[({"TEXC": [u_arch]}, None)])
        m = self.manager()
        a = m.install(self.uid_package("CAR_A_10", v0_resources={"TEXC": [u1]}))
        # On-disk archive cache file was written.
        cache_file = self.tmp / "archive-uids.json"
        self.assertTrue(cache_file.is_file())
        # In a fresh Manager with in-memory archive cache cleared, archive_uids hits the on-disk
        # cache and install/verify never re-read dngvehicles.sp or CAR_A_10's car.sp.
        car_manager._ARCHIVE_UIDS_CACHE.clear()
        m2 = self.manager()
        pkg_b = self.uid_package("CAR_B_10", v0_resources={"TEXC": [u2]})
        real_stream_uids = car_manager._stream_defined_uids
        parsed_files: list[str] = []

        def spy_stream_uids(stream):
            name = getattr(stream, "name", "<bytes>")
            parsed_files.append(str(name))
            return real_stream_uids(stream)

        with mock.patch.object(car_manager, "_stream_defined_uids", side_effect=spy_stream_uids):
            m2.install(pkg_b)
            self.assertEqual(m2.verify(), [])
        # Incoming package UIDs are extracted in-pass by dsfcar.read_for_install; neither
        # dngvehicles.sp nor CAR_A_10/car.sp nor a second parse of CAR_B_10 runs.
        self.assertEqual(parsed_files, [])
        # Staged Web Builder scenario: CAR_A_10/car.sp is absent on disk, only manager.json is present.
        (self.game / car_manager.CARS_DIR / a / "car.sp").unlink()
        m3 = self.manager()
        with self.assertRaises(SystemExit) as refused:
            m3.install(self.uid_package("CAR_CLASH_10", v0_resources={"TEXC": [u1]}))
        self.assertIn(a, str(refused.exception))
        self.assertIn(u1.hex(), str(refused.exception))

    def test_backward_compat_old_manager_json_without_uids_cache(self):
        u_arch, u1, u2 = _uid(701), _uid(702), _uid(703)
        arch_path = self.game / "Install" / "dngvehicles.sp"
        archive(arch_path, [1, 2, 4, 62], vehcs=[({"TEXC": [u_arch]}, None)])
        m = self.manager()
        a = m.install(self.uid_package("CAR_A_10", v0_resources={"TEXC": [u1]}))
        # Strip "uids" from manager.json to simulate a pre-#476 state file.
        state_path = self.game / car_manager.CARS_DIR / car_manager.STATE
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        raw.pop("uids", None)
        state_path.write_text(json.dumps(raw, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        # With CAR_A_10/car.sp present on disk, lazy fallback detects clashes on install and verify.
        m2 = self.manager()
        with self.assertRaises(SystemExit) as refused:
            m2.install(self.uid_package("CAR_B_10", v0_resources={"TEXC": [u1]}))
        self.assertIn(a, str(refused.exception))
        self.assertIn(u1.hex(), str(refused.exception))
        self.assertEqual(m2.verify(), [])
        # With CAR_A_10/car.sp absent (e.g. Web Builder staging of an uncached state), install
        # skips the uncached car gracefully without crashing and still checks the base archive.
        (self.game / car_manager.CARS_DIR / a / "car.sp").unlink()
        m3 = self.manager()
        with self.assertRaises(SystemExit) as refused:
            m3.install(self.uid_package("CAR_ARCH_10", v0_resources={"TEXC": [u_arch]}))
        self.assertIn("dngvehicles.sp", str(refused.exception))
        c = m3.install(self.uid_package("CAR_C_10", v0_resources={"TEXC": [u2]}))
        self.assertIn(c, m3.state["cars"])
        self.assertTrue(any(a in line and "skipped in UID clash check" in line for line in self.lines))

    def test_wwise_sound_id_clashes_refused_on_install_and_flagged_on_verify(self):
        """Forza sound banks must not collide with the base archive or another installed
        package; non-Forza (vanilla host sound) banks intentionally share vanilla IDs (#635)."""
        van_sbak = _synthetic_sbak(0x11110001, 0x11110002, name="vanilla_205")
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 4, 62], sbaks=[van_sbak])
        m = self.manager()
        # Two non-Forza (vanilla host sound) packages sharing vanilla's IDs install cleanly.
        h1 = m.install(self.uid_package("HOST_A_10", sbak=van_sbak))
        h2 = m.install(self.uid_package("HOST_B_10", sbak=van_sbak))
        self.assertEqual(m.verify(), [])
        # A Forza bank colliding with vanilla's archive sound ID is refused (even with --force).
        bad_van = _synthetic_sbak(0x22220001, 0x11110002, name="dsfforza_fh1_BAD_VAN")
        with self.assertRaises(SystemExit) as refused:
            m.install(self.uid_package("BAD_VAN_10", sbak=bad_van), force=True)
        self.assertIn("Wwise sound ID clash", str(refused.exception))
        self.assertIn("11110002", str(refused.exception))
        # A Forza bank with fresh IDs installs cleanly; a second Forza bank sharing an ID is refused.
        f_a = _synthetic_sbak(0x33330001, 0x33330002, name="dsfforza_fh1_FORZA_A")
        f_b_clash = _synthetic_sbak(0x44440001, 0x33330002, name="dsfforza_fh1_FORZA_B")
        f_b_ok = _synthetic_sbak(0x44440001, 0x44440002, name="dsfforza_fh1_FORZA_B")
        a = m.install(self.uid_package("FORZA_A_10", sbak=f_a))
        for force in (False, True):
            with self.assertRaises(SystemExit) as refused:
                m.install(self.uid_package("FORZA_B_10", sbak=f_b_clash), force=force)
            self.assertIn(a, str(refused.exception))
            self.assertIn("33330002", str(refused.exception))
        # Same-key upgrade with the same sound IDs succeeds.
        m.install(self.uid_package("FORZA_A_10", version=2, sbak=f_a))
        b = m.install(self.uid_package("FORZA_B_10", sbak=f_b_ok))
        self.assertEqual(m.verify(), [])
        # Manually replacing B's car.sp on disk with A's clashing bank is caught by verify().
        bad_sp = _car_sp_with_uids(self.tmp / "manual_sound_clash.sp", sbak=f_b_clash)
        (self.game / car_manager.CARS_DIR / b / "car.sp").write_bytes(bad_sp)
        problems = m.verify()
        self.assertTrue(any(a in p and b in p and "33330002" in p for p in problems), problems)
        # Removing A releases its sound IDs and cleans up manager.json when all cars are removed.
        m.remove(h1)
        m.remove(h2)
        m.remove(b)
        m.remove(a)
        self.assertNotIn("sound_ids", self.state_on_disk())
        m.install(self.uid_package("FORZA_C_10", sbak=f_a))
        self.assertEqual(m.verify(), [])


if __name__ == "__main__":
    unittest.main()
