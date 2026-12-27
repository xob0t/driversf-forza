"""tools/worktree-setup.ps1 -Sweep: in folders under the worktree roots that are no longer
git worktrees, it removes the junctions into the main checkout and only them (issue #265).
Runs on a throwaway repo in a temp folder, never the real checkout. Offline, a few seconds.

uv run python -m tests worktree_sweep
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from dsfforza import REPO

SCRIPT = REPO / "tools" / "worktree-setup.ps1"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)  # fmt: skip


def _junction(link: Path, target: Path) -> Path:
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    return link


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("data", encoding="utf-8")
    return path


def _sweep(main: Path, home: Path, *extra: str) -> str:
    env = dict(os.environ, USERPROFILE=str(home))  # the T3 root, %USERPROFILE%\.t3\worktrees\<name>
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(main / "tools" / "worktree-setup.ps1"), "-Sweep", *extra],
        check=False, capture_output=True, text=True, timeout=120, env=env,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _remove_links(folder: Path) -> None:
    # Junctions first (rmdir removes the link only), so the cleanup can't follow one.
    for child in folder.iterdir():
        if child.is_junction():
            child.rmdir()
        elif child.is_dir() and not child.is_symlink():
            _remove_links(child)


def _writable(func, path, _exc) -> None:
    # git's object files are read-only, which stops rmtree on Windows.
    Path(path).chmod(stat.S_IWRITE)
    func(path)


def test_sweep_removes_only_the_links_of_folders_that_are_no_longer_worktrees():
    tmp = Path(tempfile.mkdtemp(prefix="test-sweep-")).resolve()
    try:
        main = tmp / "main"
        data = [_file(main / "assets" / "disc.iso"), _file(main / "out" / "cache" / "c.txt"),
                _file(main / "_ref" / "r.txt"), _file(tmp / "outside" / "o.txt")]  # fmt: skip
        (main / "tools").mkdir()
        shutil.copy(SCRIPT, main / "tools")
        (main / ".gitignore").write_text("assets/\nout/\n_ref/\nworktrees/\n", encoding="utf-8")
        _git(main, "init", "-q", "-b", "master")
        _git(main, "add", "-A")
        _git(main, "commit", "-q", "-m", "init")
        _git(main, "worktree", "add", "-q", str(main / "worktrees" / "live"), "-b", "live")
        _git(main, "worktree", "add", "-q", str(main / "worktrees" / "broken"), "-b", "broken")
        _git(main, "worktree", "add", "-q", str(tmp / "wt" / "alive"), "-b", "alive")  # makes wt\ a root
        (main / "worktrees" / "broken" / ".git").unlink()  # still listed, but prunable
        home = tmp / "home"

        kept = [
            _junction(main / "worktrees" / "live" / "assets", main / "assets"),  # a live worktree
            _junction(tmp / "other" / "assets", main / "assets"),  # not a worktree root, not main-*
            _junction(main / "worktrees" / "gone" / "out" / "elsewhere", tmp / "outside"),  # not into main
            _junction(tmp / "main-clone" / "assets", main / "assets"),  # a clone of its own, not a worktree
        ]
        (tmp / "main-clone" / ".git").mkdir()
        removed = [
            _junction(main / "worktrees" / "gone" / "assets", main / "assets"),
            _junction(main / "worktrees" / "gone" / "out" / "cache", main / "out" / "cache"),
            _junction(main / "worktrees" / "broken" / "_ref", main / "_ref"),
            _junction(tmp / "main-old" / "out" / "stock", main / "out" / "cache"),  # a sibling main-*
            _junction(tmp / "wt" / "dead" / "out" / "tools-dl", main / "out" / "cache"),
            _junction(home / ".t3" / "worktrees" / "main" / "t3-x" / "assets", main / "assets"),
        ]

        out = _sweep(main, home, "-DryRun")
        assert sum(line.startswith("would unlink ") for line in out.splitlines()) == len(removed), out
        assert all(link.exists() for link in kept + removed), out

        out = _sweep(main, home)
        for link in removed:
            assert not os.path.lexists(link), out
            assert f"unlinked {link} -> " in out, out
        assert all(os.path.isjunction(link) for link in kept), out
        assert f"kept {kept[2]}" in out, out
        assert all(path.read_text(encoding="utf-8") == "data" for path in data), out
        assert "sweep: unlinked 6 link(s)" in out, out
        assert "sweep: unlinked 0 link(s)" in _sweep(main, home)
    finally:
        _remove_links(tmp)
        shutil.rmtree(tmp, onexc=_writable)


def test_worktree_setup_validates_accel_stamp_before_copying():
    """worktree-setup.ps1 copies out\\accel\\dsff_accel.dll only with a verified matching stamp."""
    import json

    from dsfforza import _accel

    tmp = Path(tempfile.mkdtemp(prefix="test-wt-accel-")).resolve()
    try:
        main = tmp / "main"
        (main / "tools" / "accel" / "src").mkdir(parents=True)
        shutil.copy(SCRIPT, main / "tools")
        (main / "tools" / "accel" / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
        (main / "tools" / "accel" / "src" / ".hidden.cpp").write_bytes(b"ignored\n")
        (main / "tools" / "accel" / "build.ps1").write_bytes(b"# build\n")
        accel = main / "src" / "dsfforza" / "_accel"
        accel.mkdir(parents=True)
        (accel / "abi.py").write_text(f"ABI_VERSION = {_accel.ABI_VERSION}\n", encoding="utf-8")
        (main / ".gitignore").write_text("out/\nworktrees/\n", encoding="utf-8")
        _git(main, "init", "-q", "-b", "master")
        _git(main, "add", "-A")
        _git(main, "commit", "-q", "-m", "init")
        wt = main / "worktrees" / "wt"
        _git(main, "worktree", "add", "-q", str(wt), "-b", "wt")

        main_dll = main / "out" / "accel" / "dsff_accel.dll"
        main_dll.parent.mkdir(parents=True)
        main_dll.write_bytes(b"MZ accel dll")
        main_stamp = main_dll.with_name("dsff_accel.build.json")
        wt_dll = wt / "out" / "accel" / "dsff_accel.dll"
        wt_stamp = wt_dll.with_name("dsff_accel.build.json")

        # Keep PATH minimal so git works and uv is omitted (avoids creating a throwaway .venv).
        git_dir = str(Path(shutil.which("git") or "").parent)
        sys32 = str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32")
        ps_env = {**os.environ, "PATH": os.pathsep.join([git_dir, sys32, f"{sys32}\\WindowsPowerShell\\v1.0"])}

        def run_setup() -> str:
            res = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(wt / "tools" / "worktree-setup.ps1"),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                env=ps_env,
                check=False,
            )
            assert res.returncode == 0, res.stdout + res.stderr
            return res.stdout

        digest = _accel.sources_digest(main / "tools" / "accel")
        good_sha = _accel.sha256_file(main_dll)

        # 1. Missing stamp -> skipped, DLL not copied.
        out = run_setup()
        assert "missing dsff_accel.build.json" in out and not wt_dll.exists(), out

        # 2. Non-dict JSON, bad sha256, bad abi (including > Int32), bad/non-string sources -> all skipped.
        for bad_text, needle in (
            ("[]", "invalid"),
            (json.dumps({"sources": digest, "sha256": "0" * 64, "abi": _accel.ABI_VERSION}), "SHA-256"),
            (json.dumps({"sources": digest, "sha256": good_sha, "abi": _accel.ABI_VERSION - 1}), "ABI"),
            (json.dumps({"sources": digest, "sha256": good_sha, "abi": 4294967296}), "ABI"),
            (json.dumps({"sources": "deadbeef", "sha256": good_sha, "abi": _accel.ABI_VERSION}), "sources"),
            (json.dumps({"sources": [], "sha256": good_sha, "abi": _accel.ABI_VERSION}), "sources"),
            (json.dumps({"sources": True, "sha256": good_sha, "abi": _accel.ABI_VERSION}), "sources"),
        ):
            main_stamp.write_text(bad_text, encoding="utf-8")
            out = run_setup()
            assert needle in out and not wt_dll.exists(), (bad_text, out)

        # 3. Valid stamp -> copied as real files (never a junction).
        main_stamp.write_text(
            json.dumps({"sources": digest, "sha256": good_sha, "abi": _accel.ABI_VERSION}),
            encoding="utf-8",
        )
        out = run_setup()
        assert "copied out\\accel\\dsff_accel.dll" in out, out
        assert wt_dll.is_file() and wt_stamp.is_file() and not wt_dll.parent.is_junction()
        assert wt_dll.read_bytes() == main_dll.read_bytes()
    finally:
        _remove_links(tmp)
        shutil.rmtree(tmp, onexc=_writable)
