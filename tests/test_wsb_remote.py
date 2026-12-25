"""Unit tests for the headless remote Linux Wine + DXVK + lavapipe test harness.

Covers:
- tools/wsb/ocean/run_test.py: config.lua generation, caption rendering, shot state
  parsing from Driver.log, CHNK v4 & v3 & package staging, hardlink safety, INI rewriting,
  and result.json schema.
- tools/wsb/ocean/host_slot.sh: LF line endings, shell syntax (when bash is available),
  slot-locking & cleanup invariants.
- tools/wsb/ocean/Dockerfile: required Wine/DXVK/lavapipe/Pillow packages.
- tools/wsb/run-series.ps1: PowerShell 5.1 syntax check and -Remote parameter validation.

uv run python -m tests wsb_remote
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

from dsfforza import REPO

OCEAN_DIR = REPO / "tools" / "wsb" / "ocean"
RUN_TEST_PY = OCEAN_DIR / "run_test.py"
HOST_SLOT_SH = OCEAN_DIR / "host_slot.sh"
DOCKERFILE = OCEAN_DIR / "Dockerfile"
RUN_SERIES_PS1 = REPO / "tools" / "wsb" / "run-series.ps1"


def _load_run_test():
    spec = importlib.util.spec_from_file_location("ocean_run_test", RUN_TEST_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_chnk(version: int, entries: int = 10) -> bytes:
    return b"CHNK" + struct.pack("<III", 0, entries, version) + b"\x00" * 32


def _make_fake_work_dir(root: Path) -> tuple[Path, Path]:
    """Create a simulated /run_work tree with a separate base game tree (hardlinked where supported)."""
    base_game = root / "base_game"
    (base_game / "Install").mkdir(parents=True)
    (base_game / "Common" / "UserLuaScripts").mkdir(parents=True)
    (base_game / "media").mkdir(parents=True)
    (base_game / "Locale" / "English").mkdir(parents=True)
    (base_game / "plugins").mkdir(parents=True)

    (base_game / "Install" / "dngvehicles.sp").write_bytes(_make_chnk(3, 500))
    (base_game / "Install" / "gui.sp").write_bytes(b"vanilla-gui")
    (base_game / "media" / "Fonts.fchunk").write_bytes(b"vanilla-fonts")
    (base_game / "Locale" / "English" / "global.fchunk").write_bytes(b"vanilla-locale")
    (base_game / "dsf_enhanced.asi").write_bytes(b"fake-enhanced-asi")
    (base_game / "dsf_enhanced.ini").write_text(
        "[Quality]\nTrafficSpawnDistanceScale=2.5\nLODEngineThresholdScale=3.0\n"
        "[Ultrawide]\nEnabled=1\n"
        "[DLSS5]\nExport=1\nHelper=1\n"
        "[DLAA]\nEnable=1\n",
        encoding="utf-8",
    )
    (base_game / "plugins" / "DriverNGHook.asi").write_bytes(b"should-be-removed")

    work_dir = root / "run_work"
    game_dir = work_dir / "game"
    for src in base_game.rglob("*"):
        rel = src.relative_to(base_game)
        dst = game_dir / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)

    profile = work_dir / "prefix" / "drive_c" / "users" / "root" / "Documents" / "Ubisoft" / "Driver San Francisco"
    (profile / "reloaded" / "savegames").mkdir(parents=True)
    (profile / "reloaded" / "savegames" / "autosave.dat").write_bytes(b"save-bytes")
    (profile / "graphics.ini").write_text(
        "Fullscreen = 1\r\nVSync = 1\r\nWidth = 3440\r\nHeight = 1440\r\nRenderQuality = 2\r\n",
        encoding="utf-8",
    )

    lua_src = work_dir / "lua"
    (lua_src / "dsfcars").mkdir(parents=True)
    (lua_src / "bootstrap.lua").write_text("-- bootstrap\n", encoding="utf-8")
    (lua_src / "dsfcars" / "clonetest.lua").write_text("-- clonetest\n", encoding="utf-8")
    return work_dir, base_game


def _run_ps_command(script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    base_env = os.environ if env is None else env
    child_env = {k: v for k, v in base_env.items() if k.lower() != "psmodulepath"}
    with tempfile.TemporaryDirectory() as tmp:
        ps = Path(tmp) / "run.ps1"
        ps.write_text(script, encoding="utf-8")
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            env=child_env,
        )


# --- config.lua generation ---------------------------------------------------------------------


def test_build_config_lua_matches_run_test_ps1_schema():
    rt = _load_run_test()
    cfg = rt.build_config_lua(
        {
            "probe_ids": "304, 266",
            "traffic_ids": "266",
            "traffic": True,
            "ahead_ids": "305",
            "drive_seconds": 12,
            "hold_mph": "30,60,90",
            "damage": True,
            "damage_panels": True,
            "damage_side": True,
            "glass_ladder": True,
            "palette": 4,
            "ui": False,
            "views": "front, nose+lit, wheel+mph60",
            "lights": True,
            "lights_drive_only": True,
            "dyno": True,
            "dyno_runs": 3,
            "dyno_start": "10, 20, 30, 1.5",
            "dyno_scan": "1,2,3;4,5,6",
            "dyno_keep": "none,pulse:5",
        },
        has_build_ported=True,
    )
    assert cfg.startswith("return { ") and cfg.endswith(" }\n")
    for expected in (
        "ids = { 304, 266 }",
        "traffic = { 266 }",
        "traffic_on = true",
        "ahead = { 305 }",
        "drive = 12",
        "hold_mph = { 30, 60, 90 }",
        "damage = true",
        "damage_panels = true",
        "damage_side = true",
        "glass_ladder = true",
        "palette = 4",
        "hide_ui = true",
        "wait_go = true",
        "register = { interesting = false }",
        'views = { "front", "nose+lit", "wheel+mph60" }',
        "lights = { dark = true, phases = false }",
        'dyno = { runs = 3, start = { 10, 20, 30, 1.5 }, scan = { 1, 2, 3, 4, 5, 6 }, keep = { "none", "pulse:5" } }',
    ):
        assert expected in cfg, f"missing {expected!r} in {cfg!r}"

    # When ui=True or menu_keys is set, hide_ui is omitted; lights without drive_only keeps phases.
    cfg_ui = rt.build_config_lua({"probe_ids": [304], "ui": True, "lights": True, "palette": -1})
    assert "hide_ui" not in cfg_ui
    assert "palette" not in cfg_ui
    assert "lights = { dark = true }" in cfg_ui


# --- Shot state parsing & caption rendering ----------------------------------------------------


def test_shot_state_tracker_and_log_tail_handle_incremental_non_utf8_and_truncation():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "Driver.log"
        # UTF-8 BOM + non-UTF-8 byte + shot line + incomplete trailing line.
        log.write_bytes(
            b"\xef\xbb\xbf[Lua] [dsfforza] caf\xe9\n"
            b"[Lua] [dsfforza] shot 1: id=304 view=chase\n"
            b"[Lua] [dsfforza] shot 2: id=304 view=front"
        )
        tracker = rt.ShotStateTracker(log)
        s1 = tracker.read()
        assert s1 == {"seq": "1", "id": "304", "view": "chase"}, s1

        # Second read with no newline added keeps state and does not re-read.
        assert tracker.read() == {"seq": "1", "id": "304", "view": "chase"}

        # Finish line 2 and add line 3.
        with log.open("ab") as fh:
            fh.write(b"\n[Lua] [dsfforza] shot 3: id=266 view=cockpit\n")
        s2 = tracker.read()
        assert s2 == {"seq": "3", "id": "266", "view": "cockpit"}, s2

        # Truncate and start fresh.
        log.write_bytes(b"[Lua] [dsfforza] shot 1: probe=305 view=shift\n")
        s3 = tracker.read()
        assert s3 == {"seq": "1", "probe": "305", "view": "shift"}, s3


def test_caption_formatting_and_pillow_strip_rendering():
    rt = _load_run_test()
    car_names = {304: "Aston Martin One-77 [AST_One77_10] (ported, host 266)"}
    cap = rt.format_shot_caption(
        "observe-03.png",
        {"seq": "4", "id": "304", "view": "chase"},
        {"seq": "5", "id": "304", "view": "front"},
        car_names,
        "after: out/dngvehicles.sp",
    )
    assert cap == (
        "observe-03  |  ID 304 Aston Martin One-77 [AST_One77_10] (ported, host 266)"
        "  |  view front  |  changed during the shot (was ID 304, view chase)  |  after: out/dngvehicles.sp"
    )

    cap_nocar = rt.format_shot_caption(
        "observe-01.png",
        {},
        {"seq": "1", "probe": "304", "view": "shift"},
        car_names,
        "label",
    )
    assert "no car (probe ID 304 next)" in cap_nocar

    # Render caption onto a synthetic 320x180 image and check dimensions, preserved pixels, and drawn text.
    img = Image.new("RGB", (320, 180), (40, 80, 120))
    out = rt.add_caption_strip(img, cap, caption_px=22)
    assert out.size == (320, 202)
    assert out.getpixel((10, 10)) == (40, 80, 120)
    assert out.getpixel((0, 180)) == (0, 0, 0)
    strip_pixels = list(out.crop((0, 180, 320, 202)).getdata())
    assert any(r > 180 and g > 180 and b > 180 for r, g, b in strip_pixels), "caption text not drawn"


# --- INI rewriting, CHNK v4 staging, packages, hardlink safety ---------------------------------


def test_rewrite_enhanced_ini_and_set_ini_key():
    rt = _load_run_test()
    raw = (
        "[Quality]\nTrafficSpawnDistanceScale=2.0\nLODEngineThresholdScale=1.5\n"
        "[Ultrawide]\nEnabled=1\n"
        "[DLSS5]\nExport=1\nHelper=1\n"
        "[DLAA]\nEnable=1\n"
    )
    rewritten = rt.rewrite_enhanced_ini(raw, guest=True)
    assert "TrafficSpawnDistanceScale=1.0" in rewritten
    assert "LODEngineThresholdScale=1.0" in rewritten
    assert "Enabled=1" in rewritten  # [Ultrawide] untouched
    assert "Export=0" in rewritten and "Helper=0" in rewritten
    assert "Enable=0" in rewritten

    ini = "; comment\n[archive]\nenabled=1\nvehicle_archive=\npackages=0\n[lua]\nbootstrap=1\n"
    updated = rt.set_ini_key(ini, "archive", "vehicle_archive", r"plugins\vehicles.sp")
    updated = rt.set_ini_key(updated, "archive", "packages", "1")
    assert "; comment" in updated
    assert r"vehicle_archive=plugins\vehicles.sp" in updated
    assert "packages=1" in updated
    assert "bootstrap=1" in updated


def test_stage_chnk_v4_keeps_vanilla_archive_and_preserves_hardlinked_base():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, base_game = _make_fake_work_dir(root)
        staged = work_dir / "staged"
        staged.mkdir()
        v4_sp = staged / "dngvehicles.sp"
        v4_sp.write_bytes(_make_chnk(4, 2500))
        (staged / "dngvehicles.lua").write_text(
            '[304] = { host = 266, media = "AST_One77_10", name = "Aston Martin One-77" }\n',
            encoding="utf-8",
        )
        asi = staged / "dsfcars.asi"
        asi.write_bytes(b"MZ...archive.vehicle_buffer_v1...")
        (staged / "dsfcars.ini").write_text("[archive]\nvehicle_archive=\npackages=0\n", encoding="utf-8")

        result: dict = {}
        notes: list[str] = []
        extended, ported_lua = rt.stage_game_and_profile(
            {
                "archive": str(v4_sp),
                "asi": str(asi),
                "probe": True,
                "probe_ids": "304",
                "resolution": "1280x720",
            },
            work_dir,
            result,
            notes.append,
        )
        assert extended is True
        assert ported_lua is not None and ported_lua.is_file()
        # Vanilla Install/dngvehicles.sp is untouched (v3), while plugins/vehicles.sp is v4.
        assert not rt.is_chnk_v4(work_dir / "game" / "Install" / "dngvehicles.sp")
        assert rt.is_chnk_v4(work_dir / "game" / "plugins" / "vehicles.sp")
        # DriverNGHook.asi is never left in plugins/.
        assert not (work_dir / "game" / "plugins" / "DriverNGHook.asi").exists()
        # dsfcars.ini has vehicle_archive=plugins\vehicles.sp.
        ini_text = (work_dir / "game" / "plugins" / "dsfcars.ini").read_text(encoding="utf-8")
        assert r"vehicle_archive=plugins\vehicles.sp" in ini_text
        # Hardlinked base_game dsf_enhanced.ini was NOT mutated when run copy was rewritten.
        assert "Export=1" in (base_game / "dsf_enhanced.ini").read_text(encoding="utf-8")
        assert "Export=0" in (work_dir / "game" / "dsf_enhanced.ini").read_text(encoding="utf-8")
        # graphics.ini updated to 1280x720 windowed while keeping RenderQuality = 2.
        gfx = (
            work_dir
            / "prefix"
            / "drive_c"
            / "users"
            / "root"
            / "Documents"
            / "Ubisoft"
            / "Driver San Francisco"
            / "graphics.ini"
        ).read_text(encoding="utf-8")
        assert "Fullscreen = 0" in gfx and "Width = 1280" in gfx and "Height = 720" in gfx
        assert "RenderQuality = 2" in gfx
        # config.lua includes register = { interesting = false } from build dngvehicles.lua.
        cfg = (work_dir / "game" / "Common" / "UserLuaScripts" / "dsfcars" / "config.lua").read_text(encoding="utf-8")
        assert "register = { interesting = false }" in cfg


def test_stage_chnk_v4_rejects_asi_without_vehicle_buffer_marker():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        staged = work_dir / "staged"
        staged.mkdir()
        v4_sp = staged / "dngvehicles.sp"
        v4_sp.write_bytes(_make_chnk(4, 2500))
        bad_asi = staged / "dsfcars.asi"
        bad_asi.write_bytes(b"MZ...old-plugin-without-v4...")

        try:
            rt.stage_game_and_profile({"archive": str(v4_sp), "asi": str(bad_asi)}, work_dir, {}, lambda _: None)
        except rt.RunFailureError as exc:
            assert "archive.vehicle_buffer_v1" in str(exc)
        else:
            raise AssertionError("expected RunFailureError for CHNK v4 without archive.vehicle_buffer_v1")


def test_stage_packages_supports_sp_and_dsfcar_and_enables_packages_ini():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        staged = work_dir / "staged"
        staged.mkdir()
        sp_file = staged / "car_a.sp"
        sp_file.write_bytes(_make_chnk(3, 3))
        dsfcar_file = staged / "AST_One77_10.dsfcar"
        with zipfile.ZipFile(dsfcar_file, "w") as zf:
            zf.writestr("car.sp", _make_chnk(3, 3))
        asi = staged / "dsfcars.asi"
        asi.write_bytes(b"MZ...archive.vehicle_buffer_v1...")
        (staged / "dsfcars.ini").write_text("[archive]\npackages=0\n", encoding="utf-8")

        result: dict = {}
        rt.stage_game_and_profile(
            {
                "use_vanilla": True,
                "asi": str(asi),
                "packages": [[304, str(sp_file)], {"id": 305, "path": str(dsfcar_file)}],
                "probe_ids": "304,305",
            },
            work_dir,
            result,
            lambda _: None,
        )
        cars_txt = (work_dir / "game" / "dsfcars" / "cars" / "cars.txt").read_text(encoding="ascii")
        assert r"304 dsfcars\cars\304_car_a.sp" in cars_txt
        assert r"305 dsfcars\cars\305_AST_One77_10.sp" in cars_txt
        assert (work_dir / "game" / "dsfcars" / "cars" / "305_AST_One77_10.sp").is_file()
        ini_text = (work_dir / "game" / "plugins" / "dsfcars.ini").read_text(encoding="utf-8")
        assert "packages=1" in ini_text
        assert len(result["packages"]) == 2


def test_stage_packages_prefixes_car_id_to_avoid_basename_collisions():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        dir_a = work_dir / "staged" / "a"
        dir_b = work_dir / "staged" / "b"
        dir_a.mkdir(parents=True)
        dir_b.mkdir(parents=True)
        (dir_a / "car.sp").write_bytes(b"CAR_A_BYTES")
        (dir_b / "car.sp").write_bytes(b"CAR_B_BYTES")
        with zipfile.ZipFile(dir_a / "pkg.dsfcar", "w") as zf:
            zf.writestr("car.sp", b"ZIP_A_BYTES")
        with zipfile.ZipFile(dir_b / "pkg.dsfcar", "w") as zf:
            zf.writestr("car.sp", b"ZIP_B_BYTES")

        staged = rt.stage_packages(
            work_dir / "game",
            [
                (304, dir_a / "car.sp"),
                (305, dir_b / "car.sp"),
                (306, dir_a / "pkg.dsfcar"),
                (307, dir_b / "pkg.dsfcar"),
            ],
        )
        assert [s["file"] for s in staged] == ["304_car.sp", "305_car.sp", "306_pkg.sp", "307_pkg.sp"]
        cars_dir = work_dir / "game" / "dsfcars" / "cars"
        assert (cars_dir / "304_car.sp").read_bytes() == b"CAR_A_BYTES"
        assert (cars_dir / "305_car.sp").read_bytes() == b"CAR_B_BYTES"
        assert (cars_dir / "306_pkg.sp").read_bytes() == b"ZIP_A_BYTES"
        assert (cars_dir / "307_pkg.sp").read_bytes() == b"ZIP_B_BYTES"


def test_stage_overlay_protects_archive_and_enhanced_files_and_chains_bootstrap():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        overlay = work_dir / "overlay"
        (overlay / "Install").mkdir(parents=True)
        (overlay / "plugins").mkdir(parents=True)
        (overlay / "Common" / "UserLuaScripts").mkdir(parents=True)
        (overlay / "media").mkdir(parents=True)
        (overlay / "Install" / "dngvehicles.sp").write_bytes(b"overlay-bad-archive")
        (overlay / "dsf_enhanced.ini").write_text("[DLAA]\nEnable=1\n", encoding="utf-8")
        (overlay / "dsf_enhanced.asi").write_bytes(b"overlay-bad-enhanced")
        (overlay / "plugins" / "DriverNGHook.asi").write_bytes(b"overlay-hook")
        (overlay / "Common" / "UserLuaScripts" / "bootstrap.lua").write_text("-- overlay bootstrap\n", encoding="utf-8")
        (overlay / "media" / "extra.bin").write_bytes(b"overlay-extra")

        result: dict = {}
        rt.stage_game_and_profile(
            {"use_vanilla": True, "overlay": str(overlay), "probe": True},
            work_dir,
            result,
            lambda _: None,
        )
        assert (work_dir / "game" / "Install" / "dngvehicles.sp").read_bytes() != b"overlay-bad-archive"
        assert "Enable=0" in (work_dir / "game" / "dsf_enhanced.ini").read_text(encoding="utf-8")
        assert (work_dir / "game" / "dsf_enhanced.asi").read_bytes() == b"fake-enhanced-asi"
        assert not (work_dir / "game" / "plugins" / "DriverNGHook.asi").exists()
        assert (work_dir / "game" / "media" / "extra.bin").read_bytes() == b"overlay-extra"
        chained = work_dir / "game" / "Common" / "UserLuaScripts" / "dsfcars" / "chained-bootstrap.lua"
        assert chained.is_file() and "overlay bootstrap" in chained.read_text(encoding="utf-8")


def test_archive_only_keeps_caption_car_names_and_unlinks_stale_root_artifacts():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, base_game = _make_fake_work_dir(root)
        # Seed hardlinked stale root artifacts (.log, .dmp, .dxvk-cache) in base_game and game_dir.
        for name in ("Driver.dxvk-cache", "crash.dmp", "extra.log"):
            src = base_game / name
            src.write_bytes(b"stale")
            dst = work_dir / "game" / name
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)

        staged = work_dir / "staged"
        staged.mkdir()
        sp = staged / "dngvehicles.sp"
        sp.write_bytes(_make_chnk(3, 500))
        (staged / "dngvehicles.lua").write_text(
            '[304] = { host = 266, media = "AST_One77_10", name = "Aston Martin One-77" }\n',
            encoding="utf-8",
        )

        result: dict = {}
        _, ported_lua = rt.stage_game_and_profile(
            {"archive": str(sp), "archive_only": True, "probe": True},
            work_dir,
            result,
            lambda _: None,
        )
        # Stale artifacts unlinked from game_dir without deleting base_game copies.
        for name in ("Driver.dxvk-cache", "crash.dmp", "extra.log"):
            assert not (work_dir / "game" / name).exists()
            assert (base_game / name).is_file()
        # -ArchiveOnly does not copy ported.lua into UserLuaScripts, but still returns it for captions.
        assert not (work_dir / "game" / "Common" / "UserLuaScripts" / "dsfcars" / "ported.lua").exists()
        assert ported_lua == staged / "dngvehicles.lua"
        names = rt.build_car_names({}, ported_lua)
        assert names[304] == "Aston Martin One-77 [AST_One77_10] (ported, host 266)"


def test_step_menu_continues_steps_after_reload_and_validates_drive_key():
    rt = _load_run_test()
    rt.validate_key_specs("Enter:1,Reload,Right:1", "Esc:1", "Up:2", drive_key="W")
    try:
        rt.validate_key_specs("", "", "", drive_key="InvalidKey")
    except ValueError as exc:
        assert "drive_key" in str(exc)
    else:
        raise AssertionError("expected ValueError for invalid drive_key")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        harness = rt.WineHarness({"work_dir": str(work_dir)}, work_dir)
        (work_dir / "game" / "Driver.log").write_text("[Lua] garage.enterGarage: true\n", encoding="utf-8")
        events: list[str] = []

        with (
            mock.patch.object(harness, "tap_key", side_effect=lambda k, **_kw: events.append(f"tap:{k}")),
            mock.patch.object(harness, "_handle_menu_reload", side_effect=lambda _q: events.append("reload")),
            mock.patch.object(harness, "save_shot", side_effect=lambda n: events.append(f"shot:{n}")),
            mock.patch.object(rt.time, "sleep"),
        ):
            reloaded = harness._step_menu("Enter:0.1,Reload,Right:0.1,Esc:0.1", r"garage\.enterGarage: true", 1, "")

        assert reloaded is True
        assert events == [
            "shot:menu-00.png",
            "tap:Enter",
            "shot:menu-01.png",
            "reload",
            "tap:Right",
            "shot:menu-02.png",
            "tap:Esc",
            "shot:menu-03.png",
        ], events


def test_start_xvfb_and_wine_sets_isolated_dxvk_env():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        harness = rt.WineHarness({"resolution": "1280x720", "work_dir": str(work_dir)}, work_dir)
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        with mock.patch.object(rt.subprocess, "Popen", return_value=fake_proc), mock.patch.object(rt.time, "sleep"):
            harness._start_xvfb_and_wine()
        assert harness.wine_env["DXVK_STATE_CACHE_PATH"] == str(work_dir / "prefix" / "dxvk-cache")
        assert harness.wine_env["DXVK_LOG_LEVEL"] == "none"
        assert (work_dir / "prefix" / "dxvk-cache").is_dir()


# --- End-to-end mocked WineHarness -> result.json schema ---------------------------------------


def test_wine_harness_result_json_schema_and_log_collection():
    rt = _load_run_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_dir, _ = _make_fake_work_dir(root)
        staged = work_dir / "staged"
        staged.mkdir()
        v4_sp = staged / "dngvehicles.sp"
        v4_sp.write_bytes(_make_chnk(4, 2000))
        asi = staged / "dsfcars.asi"
        asi.write_bytes(b"MZ...archive.vehicle_buffer_v1...")
        (staged / "dsfcars.ini").write_text("[archive]\nvehicle_archive=\n", encoding="utf-8")

        job = {
            "archive": str(v4_sp),
            "archive_name": "out/build/dngvehicles.sp",
            "asi": str(asi),
            "probe": True,
            "probe_ids": "304",
            "zoom_presses": 1,
            "shot_seconds": 1,
            "wait_seconds": 5,
            "car_names": {"304": "Test Car"},
            "work_dir": str(work_dir),
        }
        harness = rt.WineHarness(job, work_dir)

        def fake_start() -> None:
            harness.result["stage"] = "launch"
            (work_dir / "game" / "plugins" / "dsfcars.log").write_text(
                "opened plugins\\vehicles.sp (vehicle root v4)\n", encoding="utf-8"
            )
            (work_dir / "game" / "Driver.log").write_text(
                "[Lua] [dsfforza] zap level 3\n"
                "[Lua] [dsfforza] harness go after 1 ticks\n"
                "[Lua] [dsfforza] shot 1: id=304 view=chase\n"
                "[Lua] [dsfforza] id 304: PLAYER IS DRIVING IT\n"
                "[Lua] [dsfforza] done\n",
                encoding="utf-8",
            )
            (work_dir / "game" / "dsf_enhanced.log").write_text("TrafficDiag: enabled=1\n", encoding="utf-8")

        def fake_save_shot(name: str) -> None:
            if harness.caption_shots and not name.startswith("menu-"):
                before = harness.shot_tracker.read()
                after = harness.shot_tracker.read()
                harness.shot_captions[name] = rt.format_shot_caption(
                    name, before, after, harness.car_names, harness.shot_label, work_dir / "game" / "Driver.log"
                )
            (work_dir / "out" / name).write_bytes(b"png")

        with (
            mock.patch.object(harness, "_start_xvfb_and_wine", side_effect=fake_start),
            mock.patch.object(harness, "tap_key"),
            mock.patch.object(harness, "save_shot", side_effect=fake_save_shot),
            mock.patch.object(rt.time, "sleep"),
        ):
            rc = harness.run()

        assert rc == 0
        res = json.loads((work_dir / "out" / "result.json").read_text(encoding="utf-8"))
        for key in (
            "archive",
            "hook",
            "probe",
            "stage",
            "crashed",
            "error",
            "probeLines",
            "shots",
            "shotCaptionPx",
            "seconds",
            "enterPresses",
            "vehicleArchiveOpened",
            "ui",
            "saveOut",
        ):
            assert key in res, f"missing result.json key {key!r}"
        assert res["stage"] == "finished"
        assert res["crashed"] is False
        assert res["error"] is None
        assert res["hook"] is False
        assert res["vehicleArchiveOpened"] is True
        assert res["shotCaptionPx"] == 22
        assert res["ui"] == "hidden"
        assert res["saveOut"] == ["autosave.dat"]
        assert any("[dsfforza] done" in ln for ln in res["probeLines"])
        assert "observe-01.png" in res["shots"]
        assert "ID 304 Test Car" in res["shots"]["observe-01.png"]
        assert (work_dir / "out" / "events.json").is_file()
        assert (work_dir / "out" / "Driver.log").is_file()
        assert (work_dir / "out" / "dsfcars.log").is_file()
        assert (work_dir / "out" / "save" / "autosave.dat").is_file()


# --- host_slot.sh, Dockerfile, and run-series.ps1 checks ---------------------------------------


def _find_real_bash() -> str | None:
    candidates: list[str] = []
    from_path = shutil.which("bash")
    if from_path and "system32" not in from_path.lower() and "windowsapps" not in from_path.lower():
        candidates.append(from_path)
    git = shutil.which("git")
    if git:
        git_root = Path(git).resolve().parents[1]
        for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
            cand = git_root / rel
            if cand.is_file():
                candidates.append(str(cand))
    for cand in candidates:
        probe = subprocess.run([cand, "--version"], check=False, capture_output=True, text=True, timeout=15)
        if probe.returncode == 0 and "bash" in probe.stdout.lower():
            return cand
    return None


def test_host_slot_sh_has_lf_endings_and_valid_bash_syntax():
    raw = HOST_SLOT_SH.read_bytes()
    assert b"\r" not in raw, "host_slot.sh must use pure LF line endings (found CR bytes)"
    text = raw.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert 'exec 9>"$LOCKFILE"' not in text, "lockfile must not open with O_TRUNC before flock"
    for token in (
        'exec 9>>"$LOCKFILE"',
        "flock -n 9",
        ': > "$LOCKFILE"',
        "cp -al",
        "docker run --rm",
        "DOCKER_PID=$!",
        'wait "$DOCKER_PID"',
        "LP_NUM_THREADS",
        "trap cleanup EXIT",
        "trap 'exit 130' INT",
        "trap 'exit 143' TERM",
        "trap 'exit 129' HUP",
        'RUN_DIR="$(cd "$RUN_DIR" && pwd)"',
        'REMOTE_ROOT="$(cd "$REMOTE_ROOT" && pwd)"',
    ):
        assert token in text, f"missing {token!r} in host_slot.sh"

    bash = _find_real_bash()
    if bash:
        res = subprocess.run([bash, "-n", str(HOST_SLOT_SH)], check=False, capture_output=True, text=True, timeout=30)
        assert res.returncode == 0, res.stdout + res.stderr
        # Positive-integer validation fails fast on bad SLOTS / LP_THREADS.
        for bad_env in ({"DSF_OCEAN_SLOTS": "0"}, {"DSF_OCEAN_LP_THREADS": "abc"}):
            env = {**os.environ, **bad_env}
            r = subprocess.run(
                [bash, str(HOST_SLOT_SH), "/nonexistent"],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            assert r.returncode == 2, (bad_env, r.returncode, r.stdout + r.stderr)


def test_ocean_dockerfile_matches_required_packages():
    text = DOCKERFILE.read_text(encoding="utf-8")
    for token in (
        "FROM ubuntu:24.04",
        "VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json",
        "WINEARCH=win32",
        "wine32:i386",
        "xvfb",
        "xdotool",
        "imagemagick",
        "mesa-vulkan-drivers:i386",
        "python3-pil",
        "fonts-dejavu-core",
    ):
        assert token in text, f"missing {token!r} in Dockerfile"


def test_run_series_ps1_parses_and_validates_remote_flags():
    # 1. Syntax + parameter presence via PowerShell 5.1 parser.
    res = _run_ps_command(
        f"""
$ErrorActionPreference = 'Stop'
$tokens = $null; $errs = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{RUN_SERIES_PS1}', [ref]$tokens, [ref]$errs)
if ($errs.Count) {{ ($errs | ForEach-Object Message) -join "`n"; exit 1 }}
$names = @($ast.ParamBlock.Parameters | ForEach-Object {{ $_.Name.VariablePath.UserPath }})
foreach ($req in 'Remote', 'RemoteRoot', 'RemoteSlots', 'RemoteThreads', 'Packages') {{
    if ($req -notin $names) {{ throw "missing param -$req" }}
}}
Write-Output 'PARSE_OK'
"""
    )
    assert res.returncode == 0 and "PARSE_OK" in res.stdout, res.stdout + res.stderr

    # 2. Mutual exclusion and validation errors fail fast before touching VMs or SSH.
    cases = [
        (f"& '{RUN_SERIES_PS1}' -Remote ocean -Vm -Archives a.sp", "exclude each other"),
        (f"& '{RUN_SERIES_PS1}' -Remote ocean -OnHost -Archives a.sp", "exclude each other"),
        (f"$env:DSF_REMOTE_HOST = ''; & '{RUN_SERIES_PS1}' -Remote '' -Archives a.sp", "DSF_REMOTE_HOST"),
        (f"& '{RUN_SERIES_PS1}' -Remote '-oProxyCommand=x' -Archives a.sp", "must not start with '-'"),
        (f"& '{RUN_SERIES_PS1}' -Remote 'ocean bad' -Archives a.sp", "contain whitespace"),
        (f"& '{RUN_SERIES_PS1}' -Remote ocean -VmId 1 -Archives a.sp", "-VmId cannot be used with -Remote"),
        (f"& '{RUN_SERIES_PS1}' -Packages '304=a.sp'", "-Packages is only supported with -Remote"),
    ]
    for cmd, expected in cases:
        out = _run_ps_command(cmd)
        assert out.returncode != 0, f"expected failure for: {cmd}"
        combined = out.stdout + out.stderr
        assert expected in combined, f"expected {expected!r} in output for {cmd!r}, got: {combined}"

    # 3. Verify SSH/SCP option terminators and remote synchronous result handling.
    ps_text = RUN_SERIES_PS1.read_text(encoding="utf-8")
    assert "ssh -o BatchMode=yes -o ServerAliveInterval=30 -- $Target" in ps_text
    assert "scp @flags -- @ScpArgs" in ps_text
    assert (
        "if (-not $useRemote) {\r\n            $deadline" in ps_text
        or "if (-not $useRemote) {\n            $deadline" in ps_text
    )
