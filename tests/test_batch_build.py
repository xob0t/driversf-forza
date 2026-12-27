"""port_batch build's steps that need no conversion: the jobs, --resume, the earlier cars
taken, the convert line and the results split (no game files or disc images needed)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dsfforza.build import builder_version, port_batch

VERSION = "git 0123456789abcdef"  # a reusable builder version, whatever this checkout's is


def _jobs(*args) -> list[dict]:
    """port_batch.build_jobs under VERSION."""
    with mock.patch.object(builder_version, "current", lambda: VERSION):
        return port_batch.build_jobs(*args)


def _picks() -> list[port_batch.Pick]:
    picks = [
        port_batch.Pick("AAA_ONE_01", "FM4", 2001, "FM4", {"game": "FM4"}),
        port_batch.Pick("BBB_TWO_02", "FH1", 2002, "FH1,FM4", {"game": "FH1"}),
    ]
    for n, p in enumerate(picks):
        p.spool_id = 304 + n
    return picks


def test_build_jobs():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        dsf = Path(tmp) / "Game" / "Install" / "dngvehicles.sp"
        jobs = port_batch.build_jobs(_picks(), dsf, [Path("a.iso")], Path("cache"), ["--damage"], out)
        assert [j["media"] for j in jobs] == ["AAA_ONE_01", "BBB_TWO_02"]
        assert jobs[1] == {
            "builder": builder_version.current(),
            "media": "BBB_TWO_02",
            "game": "FH1",
            "year": 2002,
            "games": "FH1,FM4",
            "source": {"game": "FH1"},
            "spool_id": 305,
            "dsf": str(dsf),
            "game_dir": str(port_batch.game_from_dsf(dsf)),
            "cache": "cache",
            "isos": ["a.iso"],
            "port_options": ["--damage"],
            "sound_dir": str(out / "sound"),
            "chunk": str(out / "work" / "BBB_TWO_02.chnk"),
            "report": str(out / "work" / "BBB_TWO_02.json"),
        }


def _earlier(work: Path, job: dict, report: dict, **changed) -> None:
    """An earlier run's job, report and chunk for the job's car in work/."""
    (work / f"{job['media']}.job.json").write_text(json.dumps({**job, **changed}), encoding="utf-8")
    Path(job["report"]).write_text(json.dumps(report), encoding="utf-8")
    Path(job["chunk"]).write_text("chunk", encoding="utf-8")


def test_resume_takes_a_car_built_the_same_way():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "work").mkdir()
        work = out / "work"
        first, second = _jobs(_picks(), Path("v.sp"), [], Path("c"), ["--damage"], out)
        ok = {"media": "AAA_ONE_01", "ok": True}
        _earlier(work, first, ok)
        assert port_batch.resumed_report(first, work) == ok
        assert port_batch.resumed_report(second, work) is None  # never built here
        # The options it was asked for count, not those of a fallback.
        _earlier(work, first, ok, port_options=[], requested_options=["--damage"])
        assert port_batch.resumed_report(first, work) == ok
        # Different spool ID still resumes and marks new_id for merge (#635).
        _earlier(work, first, {**ok, "spool_id": 1}, spool_id=1)
        resumed = port_batch.resumed_report(first, work)
        assert resumed == {**ok, "spool_id": 1, "new_id": 304}
        for changed in (
            {"source": {"game": "FH1"}},
            {"dsf": "other.sp"},
            {"port_options": []},
            {"builder": "git another"},
        ):
            _earlier(work, first, ok, **changed)
            assert port_batch.resumed_report(first, work) is None, changed
        _earlier(work, first, {**ok, "ok": False})
        assert port_batch.resumed_report(first, work) is None
        (work / "AAA_ONE_01.job.json").write_text('{"spool', encoding="utf-8")  # cut short
        assert port_batch.resumed_report(first, work) is None


def test_take_earlier_resumes_and_clears_the_rest():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        work = out / "work"
        work.mkdir()
        first, second = _jobs(_picks(), Path("v.sp"), [], Path("c"), ["--damage"], out)
        ok = {"media": "AAA_ONE_01", "ok": True}
        _earlier(work, first, ok)
        _earlier(work, second, {"media": "BBB_TWO_02", "ok": True}, port_options=[])  # different options then
        (work / "BBB_TWO_02.json.tmp").write_text("half", encoding="utf-8")
        assert port_batch.take_earlier([first, second], work, resume=True, reuse=None) == {"AAA_ONE_01": ok}
        assert sorted(p.name for p in work.iterdir()) == ["AAA_ONE_01.chnk", "AAA_ONE_01.job.json", "AAA_ONE_01.json"]
        # Without --resume nothing of this folder's is taken.
        assert port_batch.take_earlier([first, second], work, resume=False, reuse=None) == {}
        assert list(work.iterdir()) == []


def test_convert_message():
    line = port_batch.convert_message(3, 4, {}, None)
    assert line.startswith("building 3 cars, 4 at a time (Idle priority") and line.endswith(")")
    assert port_batch.convert_message(3, 4, {"A": {}}, None).endswith("; 1 reused from the last run")

    reuse = SimpleNamespace(taken={"A": {}}, sources=[Path("out/build")], store=object())
    assert port_batch.convert_message(0, 4, {"A": {}}, reuse).endswith(
        f"; 1 reused from {Path('out/build')}, {port_batch.STORE}"
    )


def test_lower_priority_sets_idle_by_default():
    import os
    import subprocess
    import sys

    if os.name != "nt":
        return
    probe = (
        "import ctypes; from ctypes import wintypes; "
        "from dsfforza.build import port_batch; "
        "port_batch.lower_priority(); "
        "k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = wintypes.HANDLE; "
        "k.GetPriorityClass.argtypes = (wintypes.HANDLE,); "
        "print(k.GetPriorityClass(k.GetCurrentProcess()))"
    )
    env = {k: v for k, v in os.environ.items() if k != "DSFFORZA_GENTLE"}
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, check=True)
    assert int(out.stdout.strip()) == port_batch.gentle.IDLE, out.stdout + out.stderr


def test_split_results_keeps_plan_order():
    picks = _picks()
    skipped = [port_batch.Pick("CCC_SKIP_03", "FM4", None, "", {}, notes=["not a car", "x"])]
    results = {"BBB_TWO_02": {"media": "BBB_TWO_02", "ok": True}, "AAA_ONE_01": {"media": "AAA_ONE_01", "ok": False}}
    ok, failed = port_batch.split_results(picks, skipped, results)
    assert ok == [results["BBB_TWO_02"]]
    assert failed == [
        results["AAA_ONE_01"],
        {"media": "CCC_SKIP_03", "ok": False, "cause": "not selected", "error": "not a car; x"},
    ]


def test_a_failed_gui_step_moves_the_old_gui_aside():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        timings: dict = {}
        port_batch.move_stale_gui(out, timings)  # no gui/: nothing to move
        assert timings == {} and list(out.iterdir()) == []
        (out / "gui").mkdir()
        (out / "gui" / "hud.lua").write_text("other cars", encoding="utf-8")
        port_batch.move_stale_gui(out, timings)
        [stale] = list(out.iterdir())
        assert stale.name.startswith("gui-stale-") and timings == {"gui_stale": str(stale)}
        assert (stale / "hud.lua").read_text(encoding="utf-8") == "other cars"


def test_build_resume_takes_the_earlier_car_and_converts_the_other():
    """cmd_build --resume with an earlier car in work/: the earlier car is taken, the other
    one converted (#599)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        work = out / "work"
        work.mkdir()
        picks = _picks()
        first, _ = _jobs(picks, Path("v.sp"), [], Path("c"), ["--damage"], out)
        ok = {"media": "AAA_ONE_01", "ok": True}
        _earlier(work, first, ok)
        converted, finished = [], []

        def run_workers(todo, *_args, **_kw):
            converted.extend(j["media"] for j in todo)
            return {j["media"]: {"media": j["media"], "ok": True} for j in todo}

        def finish(*args):
            ok, failed = args[4], args[5]
            finished.append(([r["media"] for r in ok], failed))

        args = SimpleNamespace(out=out, port="--damage", progress=None, cache=Path("c"), resume=True, jobs=1)
        with (
            mock.patch.multiple(
                port_batch.build,
                common=lambda *_a: (Path("v.sp"), [], {}, {}),
                port_car_args=lambda argv: argv,
                plan_build=lambda *_a: (picks, [], 0),
                warm_caches=lambda *_a: None,
                open_reuse=lambda *_a: (None, None),
                print_version=lambda: None,
                remembered_attempts=lambda *_a: None,
                remember_seconds=lambda *_a: None,
                remember_attempts=lambda *_a: None,
                run_workers=run_workers,
                open_pack_reuse=lambda *_a: None,
                finish=finish,
            ),
            mock.patch.object(builder_version, "current", lambda: VERSION),
        ):
            port_batch.cmd_build(args)
        assert converted == ["BBB_TWO_02"]
        assert finished == [(["AAA_ONE_01", "BBB_TWO_02"], [])]


def test_convert_cars_warns_when_accel_unavailable():
    import io
    import os

    from dsfforza import _accel

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        work = out / "work"
        work.mkdir()
        jobs = _jobs(_picks()[:1], Path("v.sp"), [], Path("c"), ["--damage"], out)

        def _call(reused, st):
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(_accel, "status", return_value=st),
                mock.patch.object(port_batch.build, "run_workers", return_value={}),
                mock.patch.object(port_batch.build, "remembered_attempts", return_value=None),
                mock.patch.object(port_batch.build, "remember_seconds"),
                mock.patch.object(port_batch.build, "remember_attempts"),
                mock.patch("sys.stdout", stdout),
                mock.patch("sys.stderr", stderr),
            ):
                port_batch.convert_cars(jobs, reused, work, 1, None, progress=None)
            return stdout.getvalue(), stderr.getvalue()

        missing = _accel.AccelStatus(state="missing", detail="not found at out\\accel\\dsff_accel.dll")
        stale = _accel.AccelStatus(
            state="stale", path=Path("out/accel/dsff_accel.dll"), abi=_accel.ABI_VERSION, detail="sources changed"
        )
        loaded = _accel.AccelStatus(state="loaded", path=Path("out/accel/dsff_accel.dll"), abi=_accel.ABI_VERSION)
        disabled = _accel.AccelStatus(state="disabled", detail="DSFFORZA_NO_ACCEL=1")

        # 1. Converting >0 cars without accel or with stale accel emits WARNING on stderr.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DSFFORZA_NO_ACCEL", None)
            _, err = _call({}, missing)
            assert "WARNING:" in err and "build.ps1" in err

            _, err_stale = _call({}, stale)
            assert "WARNING:" in err_stale and "stale" in err_stale

            # 2. All cars reused (0 to convert) -> no warning.
            _, err_reused = _call({"AAA_ONE_01": {"ok": True}}, missing)
            assert err_reused == ""

            # 3. Accel loaded -> silent on stdout (no accel banner) and stderr.
            out_ok, err_ok = _call({}, loaded)
            assert "native accelerator" not in out_ok and err_ok == ""

            # 4. Disabled via env -> silent on stdout (no accel banner) and stderr.
            out_dis, err_dis = _call({}, disabled)
            assert "native accelerator" not in out_dis and err_dis == ""


def test_port_car_main_warns_once_when_accel_unavailable():
    import io
    import os

    from dsfforza import _accel
    from dsfforza.build import port_car

    with tempfile.TemporaryDirectory() as tmp:
        dsf = Path(tmp) / "dngvehicles.sp"
        out = Path(tmp) / "out.sp"
        dsf.write_bytes(b"")
        for st in (
            _accel.AccelStatus(state="missing", detail="not found"),
            _accel.AccelStatus(
                state="stale", path=Path("out/accel/dsff_accel.dll"), abi=_accel.ABI_VERSION, detail="sources changed"
            ),
        ):
            err_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel, "status", return_value=st),
                mock.patch.object(port_car.gentle, "set_idle"),
                mock.patch.object(port_car.gentle, "apply"),
                mock.patch.object(port_car.game_paths, "vanilla", return_value=dsf),
                mock.patch.object(port_car, "roster", side_effect=RuntimeError("stop-after-warning")),
                mock.patch("sys.stderr", err_buf),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                try:
                    port_car.main(["--dsf", str(dsf), "--out", str(out), "--car", "NIS_370Z_10"])
                except RuntimeError as exc:
                    assert str(exc) == "stop-after-warning"
            assert err_buf.getvalue().count("WARNING:") == 1
