"""tools/wsb/run-series.ps1 offline argument checks (reader limits, VM save carryover).

uv run python -m tests run_series
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from dsfforza import REPO

SCRIPT = REPO / "tools" / "wsb" / "run-series.ps1"
GARAGE_TESTS = REPO / "tools" / "asi" / "test" / "garage-tests.ps1"


def _run_series(archive: Path, *extra: str, vm_flag: bool = True) -> subprocess.CompletedProcess:
    # -VmId names no VM: should the check let the archive through, the series fails at the
    # pool instead of taking one of this PC's test VMs.
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Archives",
        str(archive.relative_to(REPO)),
        *(("-Vm",) if vm_flag else ()),
        "-VmId",
        "no-such-vm",
        "-GamePath",
        str(archive.parent),
        *extra,
    ]
    return subprocess.run(args, check=False, capture_output=True, text=True, timeout=120)  # fmt: skip


def _archive(folder: Path, entries: int) -> Path:
    path = folder / "dngvehicles.sp"
    path.write_bytes(b"CHNK" + struct.pack("<III", 16, entries, 3))
    return path


def test_archive_past_the_vanilla_reader_needs_asi():
    (REPO / "out").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="test-run-series-", dir=REPO / "out"))
    try:
        result = _run_series(_archive(folder, 1101))
        assert result.returncode != 0
        assert "1101 root entries" in result.stdout + result.stderr, result.stdout + result.stderr
        # -NoAsi (and an archive the vanilla reader takes) pass the check and reach the VM pool,
        # both with -Vm and when neither -Vm nor -OnHost is given (VM is the default).
        for archive, extra, vm_flag in (
            (_archive(folder, 1101), ("-NoAsi",), True),
            (_archive(folder, 1100), (), True),
            (_archive(folder, 1100), (), False),
        ):
            result = _run_series(archive, *extra, vm_flag=vm_flag)
            assert result.returncode != 0
            output = result.stdout + result.stderr
            assert "root entries" not in output and "no-such-vm" in output, output
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_save_carryover_argument_guards():
    (REPO / "out").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="test-run-series-save-", dir=REPO / "out"))
    try:
        archive = _archive(folder, 1100)
        empty_dir = folder / "empty"
        empty_dir.mkdir()
        valid_save = folder / "save-in"
        valid_save.mkdir()
        (valid_save / "autosave.dat").write_bytes(b"\x00" * 16)
        save_out = folder / "save-out"

        # -SaveIn / -SaveOut are refused with -OnHost.
        for extra in (("-OnHost", "-SaveIn", str(valid_save)), ("-OnHost", "-SaveOut", str(save_out))):
            res = _run_series(archive, *extra, vm_flag=False)
            assert res.returncode != 0
            out = res.stdout + res.stderr
            assert "for -Vm only" in out, out

        # Missing folder or missing autosave.dat in -SaveIn fails before touching the VM pool.
        res = _run_series(archive, "-SaveIn", str(folder / "missing"))
        assert res.returncode != 0
        assert "no folder" in res.stdout + res.stderr, res.stdout + res.stderr

        res = _run_series(archive, "-SaveIn", str(empty_dir))
        assert res.returncode != 0
        assert "no autosave.dat" in res.stdout + res.stderr, res.stdout + res.stderr

        # -SaveOut inside the host Driver profile is refused.
        docs = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", "[Environment]::GetFolderPath('MyDocuments')"],
            text=True,
            timeout=30,
        ).strip()
        host_profile = Path(docs) / "Ubisoft" / "Driver San Francisco" / "reloaded" / "savegames"
        res = _run_series(archive, "-SaveOut", str(host_profile))
        assert res.returncode != 0
        assert "host Driver profile" in res.stdout + res.stderr, res.stdout + res.stderr

        # Valid -SaveIn and -SaveOut pass validation and reach the VM pool.
        res = _run_series(archive, "-SaveIn", str(valid_save), "-SaveOut", str(save_out))
        assert res.returncode != 0
        assert "no-such-vm" in res.stdout + res.stderr, res.stdout + res.stderr
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_garage_tests_requires_savedir_for_vm_vanilla():
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(GARAGE_TESTS),
        "-Only",
        "vanilla",
        "-Vm",
    ]
    res = subprocess.run(args, check=False, capture_output=True, text=True, timeout=60)
    assert res.returncode != 0
    assert "-SaveDir" in res.stdout + res.stderr, res.stdout + res.stderr
