"""Game-folder install, uninstall, status and migration operations for dsfcars.

Single Python implementation behind both `dsff install` (in-process from
`src/dsfforza/build/install.py`) and the thin `tools/install.ps1` compatibility shim.

Calls `dsfforza.build.car_manager` in-process and uses `dsfforza.build.thirdparty`
as the single source of truth for pinned DriverNGHook / Ultimate ASI Loader downloads.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import datetime
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dsfforza import REPO
from dsfforza.build import _fs

# --- constants ------------------------------------------------------------------------------

VANILLA_ARCHIVE_SHA256 = (
    "0DDC885E23028F708A92A2426B643938A6934C99204C780E01755C5B7778AE35"  # Install\dngvehicles.sp 1.04
)
VANILLA_FILES = {  # the other files a merged install (up to v0.1.8) replaced (English install), for dsff report
    "Install/gui.sp": "AADB62925387307AF7E2BC5091D5E583823E553C23D4E71C5DD6BB71936DA11F",
    "media/Fonts.fchunk": "23B1724A878CB9937A764B55F7ADCF0E2D7403C0C63E8504A78566D8EE4602F2",
    "Locale/English/global.fchunk": "BA892E734B66A8AA08B98A19CEC32CE1A540792A02205D0AB3FB38BD599A96B8",
}
VANILLA_HASHES = {
    "Install\\dngvehicles.sp": VANILLA_ARCHIVE_SHA256,
    **{k.replace("/", "\\"): v for k, v in VANILLA_FILES.items()},
}
VC_REDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x86.exe"
ASI_LOADER_NAMES = (
    "dinput8.dll",
    "winmm.dll",
    "version.dll",
    "d3d9.dll",
    "dsound.dll",
    "xinput1_3.dll",
    "wininet.dll",
    "winhttp.dll",
    "dinput.dll",
    "vorbisFile.dll",
    "binkw32.dll.asi",
)

BACKUP_DIR = "dsfcars-backup"
MANIFEST_NAME = "install.json"
RECORD_FOLDERS = (BACKUP_DIR, "dsfforza-backup")

LEGACY_FOLDERS = (
    ("dsfforza-backup", BACKUP_DIR),
    ("dsfforza", "dsfcars"),
    ("Common\\UserLuaScripts\\dsfforza", "Common\\UserLuaScripts\\dsfcars"),
)
LEGACY_PLUGIN = ("plugins\\dsfforza.asi", "plugins\\dsfforza.ini")
LEGACY_LOG = "plugins\\dsfforza.log"
MERGED_LUA = (
    "Common\\UserLuaScripts\\dsfcars\\ported.lua",
    "Common\\UserLuaScripts\\dsfcars\\hud.lua",
)
CREATED_DIR_CANDIDATES = (
    "plugins",
    "plugins\\DriverNGHook",
    "Common",
    "Common\\UserLuaScripts",
    "Common\\UserLuaScripts\\dsfcars",
)
# Every player/test bootstrap we have installed (first three from before the rename to dsfcars).
OUR_BOOTSTRAP_HEADERS = (
    "-- dsfforza player bootstrap: registers the added Forza cars with the game.",
    "-- DriverNGHook user bootstrapper for dsfforza tests.",
    "-- Test bootstrap for dsfforza.asi garage/save runs (tools/asi/test): the",
    "-- dsfcars player bootstrap: registers the added cars with the game.",
    "-- DriverNGHook user bootstrapper for dsfcars tests.",
    "-- Test bootstrap for dsfcars.asi garage/save runs (tools/asi/test): the",
)

_LIST_RENAME_RE = re.compile(r"(?im)(^\d+[ \t]+|\|)dsfforza\\")


class InstallError(Exception):
    """A refusal or file-system failure during install, uninstall, or migrate."""


# --- probes & low-level helpers -------------------------------------------------------------


def sha256(path: Path) -> str:
    """A file's SHA-256 as upper-case hex."""
    return _fs.sha256_file(path).upper()


def running_processes(name: str) -> list[Path | None]:
    """The image paths of running processes called `name` (None where Windows won't say)."""
    if os.name != "nt":
        return []
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", ctypes.c_long),
            ("flags", wintypes.DWORD),
            ("exe", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    snap = k32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    pids = []
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(Entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.exe.lower() == name.lower():
                pids.append(entry.pid)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    out: list[Path | None] = []
    for pid in pids:
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        path = None
        if handle:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                path = Path(buffer.value)
            k32.CloseHandle(handle)
        out.append(path)
    return out


def game_running(game: Path, processes=running_processes) -> bool:
    """Driver.exe runs from this game folder (one whose path Windows won't give counts too)."""
    folder = Path(game).resolve()
    return any(path is None or path.parent.resolve() == folder for path in processes("Driver.exe"))


def vc_runtime_x86() -> bool:
    """The Visual C++ 2015-2022 x86 runtime DriverNGHook needs."""
    if os.name != "nt":
        return True
    import winreg

    for key in (
        r"SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\X86",
        r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\X86",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                if winreg.QueryValueEx(handle, "Installed")[0] == 1:
                    return True
        except OSError:
            continue
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    system = windir / "SysWOW64" if (windir / "SysWOW64").is_dir() else windir / "System32"
    return (system / "vcruntime140.dll").is_file() and (system / "msvcp140.dll").is_file()


def find_asi_loader(game: Path) -> str | None:
    """The ASI loader DLL in the game folder, or None."""
    for name in ASI_LOADER_NAMES:
        path = Path(game) / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"InitializeASI" in data or b"asi-loader" in data.lower():
            return name
    return None


def norm_rel(relative: str | Path) -> str:
    """Game-relative path with Windows backslashes (as stored in install.json)."""
    return str(relative).replace("/", "\\").strip("\\")


def rel_path(root: Path, relative: str) -> Path:
    """Join a backslash-separated relative path under `root`."""
    parts = [p for p in norm_rel(relative).split("\\") if p]
    return Path(root).joinpath(*parts)


def resolve_game(game: Path) -> Path:
    """Validate and resolve `game` to its canonical long path (expanding 8.3 short names)."""
    path = Path(game)
    if not path.is_dir():
        raise InstallError(f"Game folder not found: {game}")
    resolved = path.resolve()
    if not (resolved / "Driver.exe").is_file():
        raise InstallError(f"Driver.exe not found in {resolved}; --game must be the Driver: San Francisco folder.")
    return resolved


def is_our_bootstrap(path: Path) -> bool:
    """Whether `path` starts with one of our known bootstrap headers."""
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return False
    first = next((line.strip() for line in lines if line.strip()), "")
    return first in OUR_BOOTSTRAP_HEADERS


def now_iso() -> str:
    """Local ISO-8601 timestamp without fractional seconds."""
    return datetime.datetime.now().isoformat(timespec="seconds")


def remove_file_retry(path: Path, *, tries: int = 5, delay: float = 2.0) -> bool:
    """Delete a file, retrying while another process holds it. Returns True when gone."""
    for attempt in range(1, tries + 1):
        if not path.exists():
            return True
        try:
            path.unlink()
        except OSError:
            if attempt < tries:
                time.sleep(delay)
        else:
            return True
    return not path.exists()


def remove_backup_folder(backup_dir: Path, mpath: Path, *, log=print) -> bool:
    """Remove backups first, install.json last, so a partial removal stays marked uninstalled."""
    if not backup_dir.exists():
        return True
    left: list[str] = []
    for file in sorted(p for p in backup_dir.rglob("*") if p.is_file()):
        if file == mpath:
            continue
        if not remove_file_retry(file):
            left.append(norm_rel(file.relative_to(backup_dir)))
    if left:
        log(
            f"  WARNING: could not delete {', '.join(left)} (in use by another process); left in {backup_dir}. "
            "It is not needed any more: delete the folder later, or the next install reuses it."
        )
        return False
    remove_file_retry(mpath)
    dirs = sorted((p for p in backup_dir.rglob("*") if p.is_dir()), key=lambda p: len(str(p)), reverse=True)
    for folder in dirs:
        with contextlib.suppress(OSError):
            folder.rmdir()
    with contextlib.suppress(OSError):
        backup_dir.rmdir()
    return not backup_dir.exists()


# --- manifest I/O & bookkeeping -------------------------------------------------------------


def manifest_path(game: Path) -> Path:
    return Path(game) / BACKUP_DIR / MANIFEST_NAME


def _clear_readonly(path: Path) -> None:
    if path.exists():
        with contextlib.suppress(OSError):
            path.chmod(stat.S_IWRITE | stat.S_IREAD)


def _copy_file(source: Path, target: Path) -> None:
    _clear_readonly(target)
    shutil.copy2(source, target)
    _clear_readonly(target)


def _unlink_force(path: Path) -> None:
    _clear_readonly(path)
    path.unlink()


def read_manifest(game: Path) -> dict[str, Any] | None:
    """Read `<game>/dsfcars-backup/install.json` (accepting a UTF-8 BOM), or None if absent."""
    path = manifest_path(game)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise InstallError(f"{path} is unreadable: {error}") from error
    if not isinstance(data, dict):
        raise InstallError(f"{path} is unreadable: expected a JSON object")
    return data


def read_install_record(game: Path, *, strict: bool = False) -> dict[str, Any] | None:
    """`<game>/dsfcars-backup/install.json`, else an older install's `dsfforza-backup/install.json`."""
    for folder in RECORD_FOLDERS:
        path = Path(game) / folder / MANIFEST_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            if strict:
                raise InstallError(f"{path} is unreadable: {error}") from error
            continue
        if isinstance(data, dict):
            return data
        if strict:
            raise InstallError(f"{path} is unreadable: expected a JSON object")
    return None


def installed(record: dict[str, Any] | None) -> bool:
    """Whether an install record represents an install still in place (not uninstalled)."""
    return bool(record) and record.get("state") != "uninstalled"


def write_manifest(game: Path, manifest: dict[str, Any]) -> None:
    """Atomically write `<game>/dsfcars-backup/install.json`."""
    mpath = manifest_path(game)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    temp = mpath.with_name(mpath.name + ".tmp")
    temp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temp.replace(mpath)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)


class ManifestWriter:
    """Copies files into the game folder while backing up originals and updating install.json."""

    def __init__(self, game: Path, manifest: dict[str, Any], *, log=print):
        self.game = Path(game)
        self.backup_dir = self.game / BACKUP_DIR
        self.manifest = manifest
        self.log = log

    def install_file(self, source: Path, relative: str) -> dict[str, Any]:
        """Copy `source` to `<game>/<relative>`, backing up an existing file first."""
        rel_str = norm_rel(relative)
        target = rel_path(self.game, rel_str)
        entry: dict[str, Any] = {
            "path": rel_str,
            "action": "created",
            "original_sha256": None,
            "backup": None,
            "installed_sha256": None,
        }
        if target.is_file():
            orig_hash = sha256(target)
            entry["original_sha256"] = orig_hash
            backup = rel_path(self.backup_dir, rel_str)
            if backup.is_file() and sha256(backup) == orig_hash:
                self.log(f"  (reusing the backup of {rel_str} left by an earlier install)")
            else:
                backup.parent.mkdir(parents=True, exist_ok=True)
                _copy_file(target, backup)
                if sha256(backup) != orig_hash:
                    raise InstallError(f"backup of {rel_str} does not match the original")
            entry["action"] = "replaced"
            entry["backup"] = rel_str
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
        # Recorded before changing the game file so an interruption can be undone.
        self.manifest["entries"].append(entry)
        write_manifest(self.game, self.manifest)
        _copy_file(source, target)
        inst_hash = sha256(target)
        if inst_hash != sha256(source):
            raise InstallError(f"copy of {rel_str} failed (hash mismatch)")
        entry["installed_sha256"] = inst_hash
        write_manifest(self.game, self.manifest)
        self.log(f"  {entry['action']:<8} {rel_str}")
        return entry

    def install_text(self, text: str, relative: str) -> dict[str, Any]:
        """Write UTF-8 text (no BOM) to `<game>/<relative>` with full manifest tracking."""
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False) as tmp:
            tmp.write(text)
            tmp_path = Path(tmp.name)
        try:
            return self.install_file(tmp_path, relative)
        finally:
            tmp_path.unlink(missing_ok=True)

    def update_file(self, source: Path, relative: str) -> dict[str, Any]:
        """Update an existing live entry's file in place (preserving its original/backup)."""
        rel_str = norm_rel(relative)
        live = [
            e
            for e in self.manifest.get("entries", [])
            if isinstance(e, dict) and e.get("path") == rel_str and not e.get("done")
        ]
        if not live:
            return self.install_file(source, rel_str)
        entry = live[-1]
        target = rel_path(self.game, rel_str)
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_file(source, target)
        inst_hash = sha256(target)
        if inst_hash != sha256(source):
            raise InstallError(f"copy of {rel_str} failed (hash mismatch)")
        entry["installed_sha256"] = inst_hash
        write_manifest(self.game, self.manifest)
        self.log(f"  updated  {rel_str}")
        return entry

    def update_text(self, text: str, relative: str) -> dict[str, Any]:
        """Update a live text entry in place (preserving its original/backup)."""
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False) as tmp:
            tmp.write(text)
            tmp_path = Path(tmp.name)
        try:
            return self.update_file(tmp_path, relative)
        finally:
            tmp_path.unlink(missing_ok=True)


# --- build, plugin & third-party resolution -------------------------------------------------


def package_problem(build: Path) -> str | None:
    """Why a build's car packages can't be installed, or None: its packaging failed
    (batch-report.json timings packages_error), or <build>/packages doesn't hold exactly
    one package per car of its manifest."""
    from dsfforza.build import dsfcar

    build = Path(build)
    try:
        report = json.loads((build / "batch-report.json").read_text(encoding="utf-8"))
        error = (report.get("timings_s") or {}).get("packages_error")
    except (OSError, ValueError, AttributeError):
        error = None
    if error:
        return f"the build's car packages failed ({error})"
    try:
        cars = json.loads((build / "dngvehicles.json").read_text(encoding="utf-8"))["cars"]
        want = {dsfcar.key_of(str(c["game"]), c["media"]) for c in cars}
    except (OSError, ValueError, KeyError, TypeError):
        return f"{build / 'dngvehicles.json'} is missing or unreadable"
    have = {p.name[: -len(dsfcar.SUFFIX)] for p in (build / "packages").glob(f"*{dsfcar.SUFFIX}") if p.is_file()}
    if not have:
        return f"{build} has no car packages (built without --packages)"
    if have != want:
        extra, missing = sorted(have - want), sorted(want - have)
        return (
            f"{build / 'packages'} doesn't match the build: {len(missing)} cars without a package"
            f"{' (' + ', '.join(missing[:3]) + ')' if missing else ''}, {len(extra)} packages of other cars"
            f"{' (' + ', '.join(extra[:3]) + ')' if extra else ''}"
        )
    return None


def check_build_packages(build: Path) -> tuple[list[Path], dict[str, Any]]:
    """Validate `<build>/packages/*.dsfcar` and `dngvehicles.json`; return `(package_files, manifest)`."""
    from dsfforza.build import dsfcar

    folder = Path(build)
    if not folder.is_dir():
        raise InstallError(f"Build folder not found: {build}")
    folder = folder.resolve()
    problem = package_problem(folder)
    if problem:
        raise InstallError(f"{problem}. Build again with --packages.")
    manifest = json.loads((folder / "dngvehicles.json").read_text(encoding="utf-8"))
    built_from = manifest.get("vanilla_sha256") or manifest.get("stock_sha256")
    if built_from and str(built_from).upper() != VANILLA_ARCHIVE_SHA256:
        raise InstallError("the build was made from a different vanilla archive")
    files = sorted(p for p in (folder / "packages").glob(f"*{dsfcar.SUFFIX}") if p.is_file())
    return files, manifest


def _retained_ids(game: Path) -> dict[str, int]:
    from dsfforza.build import car_manager

    # Constructing a Manager can upgrade an older state on disk. Preflight
    # is read-only, including for --dry-run and pre-rename installs.
    state = game / car_manager.CARS_DIR / car_manager.STATE
    legacy = game / "dsfforza" / "cars" / car_manager.STATE
    if not state.exists() and legacy.exists():
        state = legacy
    # migrate_legacy moves both the manager state and the merged Lua
    # directory before _seed_merged_ids runs. Read the same inputs here.
    ported = game / car_manager.PORTED
    if not ported.exists():
        ported = game / "Common" / "UserLuaScripts" / "dsfforza" / "ported.lua"
    ids = car_manager.merged_cars(ported)
    if state.exists():
        ids.update(json.loads(state.read_text(encoding="utf-8"))["ids"])
    return ids


def _check_install_ids(
    game: Path, packages: list[Path], plugin: Path, roster_ids: dict[str, int] | None = None
) -> None:
    """Check the effective ID map before removing a previous install."""
    from dsfforza.build import car_manager

    ids = _retained_ids(game) if roster_ids is None else roster_ids
    # The merged archive may be replaced by its backup before allocation.
    # A restored file can have the same size and mtime, so do not cache this read.
    taken = car_manager.read_archive_ids(game / car_manager.ARCHIVE) | car_manager.reserved_ids() | set(ids.values())
    free = (i for i in car_manager.id_order() if i not in taken)
    requirements = set()
    try:
        for path in packages:
            model_id = ids.get(path.stem)
            if model_id is None:
                model_id = next(free, None)
            if model_id is None:
                raise InstallError(f"No free model ID for {path.stem}. Existing reservations use the remaining IDs.")
            requirements.update(car_manager.id_requirements(model_id))
        car_manager.check_plugin(plugin, requirements, "package roster")
    except SystemExit as exc:
        raise InstallError(str(exc)) from exc


def plugin_has_lua_bootstrap(asi_path: Path | None) -> bool:
    """Whether `asi_path` advertises the built-in `lua.bootstrap` capability."""
    if asi_path is None or not Path(asi_path).is_file():
        return False
    from dsfforza.build import car_manager

    caps = car_manager.plugin_capabilities(Path(asi_path))
    return bool(caps and "lua.bootstrap" in caps)


def resolve_plugin(
    asi_path: Path | None,
    package_files: list[Path] | None = None,
    *,
    repo: Path = REPO,
) -> tuple[Path, str]:
    """Locate `dsfcars.asi`, prepare `dsfcars.ini` with `packages=1`, and verify capabilities in-process."""
    from dsfforza.build import car_manager, dsfcar

    if asi_path is not None:
        asi_file = Path(asi_path)
    else:
        asi_file = Path(repo) / "out" / "asi" / "dsfcars.asi"
        bundled = Path(repo) / "plugin" / "dsfcars.asi"
        if not asi_file.is_file() and bundled.is_file():
            asi_file = bundled
    if not asi_file.is_file():
        raise InstallError(
            f"dsfcars.asi not found: {asi_file} (build it with tools\\asi\\build.ps1, or pass --asi). It loads the cars."
        )
    asi_file = asi_file.resolve()
    ini_path = asi_file.with_suffix(".ini")
    if not ini_path.is_file():
        ini_path = Path(repo) / "tools" / "asi" / "dsfcars.ini"
    if not ini_path.is_file():
        raise InstallError(f"dsfcars.ini not found beside {asi_file} or at {ini_path}")
    ini_text = re.sub(r"(?m)^packages=0", "packages=1", ini_path.read_text(encoding="utf-8"))
    if not re.search(r"(?m)^packages=1", ini_text):
        raise InstallError(f"{ini_path} has no [archive] packages switch: an older plugin?")
    requires = {r for p in (package_files or []) for r in dsfcar.requires_of(p)}
    try:
        car_manager.check_plugin(asi_file, requires, "check-plugin")
    except SystemExit as exc:
        raise InstallError(str(exc)) from exc
    return asi_file, ini_text


def _fetch_thirdparty(key: str, *, download: bool, missing_msg: str, repo: Path, log) -> Path:
    from dsfforza.build import thirdparty

    if not download and not thirdparty.ready(key, repo=repo):
        raise InstallError(missing_msg)
    try:
        return thirdparty.fetch(key, repo=repo, log=log)
    except thirdparty.DownloadError as exc:
        raise InstallError(str(exc)) from exc


def _unpack_temp(src: Path, prefix: str, unpack_fn) -> Path:
    from dsfforza.build import thirdparty

    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        unpack_fn(src, tmp)
    except thirdparty.DownloadError as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        raise InstallError(str(exc)) from exc
    return tmp


def get_hook_dir(
    hook_archive: Path | None,
    *,
    download: bool,
    repo: Path = REPO,
    log=print,
) -> tuple[Path, Path | None]:
    """Return `(folder_with_plugins, temp_dir_or_none)` for the pinned DriverNGHook release."""
    from dsfforza.build import thirdparty

    if hook_archive is not None:
        src = Path(hook_archive)
        if src.is_dir():
            if not (src / "plugins" / "DriverNGHook.asi").is_file():
                raise InstallError(f"{src} has no plugins\\DriverNGHook.asi")
            return src.resolve(), None
        if not src.is_file():
            raise InstallError(f"hook archive not found: {src}")
        tmp = _unpack_temp(src, "dsfforza-hook-", thirdparty.unpack)
        if not (tmp / "plugins" / "DriverNGHook.asi").is_file():
            shutil.rmtree(tmp, ignore_errors=True)
            raise InstallError(f"{src} has no plugins\\DriverNGHook.asi")
        return tmp, tmp

    tool = thirdparty.TOOLS["dnghook"]
    folder = _fetch_thirdparty(
        "dnghook",
        download=download,
        missing_msg=(
            f"DriverNGHook {tool.version} is needed. Download {tool.file} from {tool.url} "
            "and pass --hook-archive <path>, or allow download."
        ),
        repo=repo,
        log=log,
    )
    return folder, None


def get_asi_loader_dll(
    asi_loader: Path | None,
    *,
    download: bool,
    repo: Path = REPO,
    log=print,
) -> tuple[Path, Path | None]:
    """Return `(dinput8_dll_path, temp_dir_or_none)` for the Ultimate ASI Loader."""
    from dsfforza.build import thirdparty

    if asi_loader is not None:
        source = Path(asi_loader)
        if not source.is_file():
            raise InstallError(f"ASI loader not found: {source}")
    else:
        tool = thirdparty.TOOLS["asi-loader"]
        source = _fetch_thirdparty(
            "asi-loader",
            download=download,
            missing_msg=(
                f"No ASI loader in the game folder. dsfcars.asi needs the Ultimate ASI Loader: "
                f"download {tool.url} and pass --asi-loader <zip or dinput8.dll>, or allow download."
            ),
            repo=repo,
            log=log,
        )

    if source.suffix.lower() == ".zip":
        tmp = _unpack_temp(source, "dsfforza-asi-", thirdparty.unpack_zip)
        dll = next((p for p in tmp.rglob("*") if p.is_file() and p.name.lower() == "dinput8.dll"), None)
        if dll is None:
            shutil.rmtree(tmp, ignore_errors=True)
            raise InstallError(f"no dinput8.dll in {source}")
        return dll, tmp
    return source.resolve(), None


# --- in-process car manager wrappers --------------------------------------------------------


def _compact_tool(game: Path) -> Path:
    """Require file compression support before uninstalling an existing roster."""
    if os.name != "nt":
        raise InstallError("--compress-cars requires Windows and a volume with file compression")
    tool = Path(os.environ["SYSTEMROOT"]) / "System32" / "compact.exe"
    flags = ctypes.c_ulong()
    kernel = ctypes.windll.kernel32
    volume = ctypes.create_unicode_buffer(32768)
    if not (
        tool.is_file()
        and (tool.parent / "WofUtil.dll").is_file()
        and kernel.GetVolumePathNameW(str(game), volume, len(volume))
        and kernel.GetVolumeInformationW(volume, None, 0, None, None, ctypes.byref(flags), None, 0)
        and flags.value & 0x10  # Win32 FILE_FILE_COMPRESSION
    ):
        raise InstallError(f"Windows file compression is unavailable at {game}")
    return tool


def _compress_car(tool: Path, path: Path) -> None:
    import subprocess

    # XPRESS8K uses Windows Overlay Filter compression for read-mostly
    # files. Limit it to the new immutable archive. Normal NTFS compression
    # exhausted the test volume during readback (research/fh4-import.md).
    proc = subprocess.run([str(tool), "/C", "/EXE:XPRESS8K", "/Q", str(path)], capture_output=True, check=False)
    external = ctypes.c_int()
    if (
        proc.returncode
        or ctypes.windll.WofUtil.WofIsExternalFile(str(path), ctypes.byref(external), None, None, None)
        or not external.value
    ):
        raise InstallError(f"Could not compress staged car {path}")


def _stage_package_for_install(manager, idx: int, path: Path, compact: Path | None = None):
    from dsfforza.build import dsfcar

    manifest, car_sp, images, uids, sound_ids = dsfcar.read_for_install(path)
    staged = manager.cars_dir / f".stage-{idx}-{manifest['key']}.new"
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True, exist_ok=True)
    try:
        manager._stage(staged, manifest, car_sp, images)
        if compact is not None:
            _compress_car(compact, staged / dsfcar.CAR)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return manifest, car_sp, images, uids, sound_ids, staged


def _install_packages_parallel(manager, package_files: list[Path], compact: Path | None = None) -> None:
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    n_pkgs = len(package_files)
    manager.cars_dir.mkdir(parents=True, exist_ok=True)
    workers = min(8, os.cpu_count() or 8, n_pkgs)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()
        it = enumerate(package_files)
        for _ in range(min(workers * 2, n_pkgs)):
            idx, path = next(it)
            pending.append(pool.submit(_stage_package_for_install, manager, idx, path, compact))
        try:
            while pending:
                manifest, car_sp, images, uids, sound_ids, staged = pending.popleft().result()
                nxt = next(it, None)
                if nxt is not None:
                    pending.append(pool.submit(_stage_package_for_install, manager, nxt[0], nxt[1], compact))
                try:
                    manager._install_loaded(
                        manifest,
                        car_sp,
                        images,
                        uids=uids,
                        sound_ids=sound_ids,
                        car_sha256=manifest["car"]["sha256"],
                        pre_staged=staged,
                    )
                except BaseException:
                    shutil.rmtree(staged, ignore_errors=True)
                    raise
        except BaseException:
            for fut in pending:
                fut.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            for fut in pending:
                if not fut.cancelled() and fut.exception() is None:
                    shutil.rmtree(fut.result()[5], ignore_errors=True)
            raise


def _roster_ids(path: Path, files: list[Path], game: Path) -> dict[str, int]:
    """An explicit full replacement ID map, validated before removing anything.

    Allow inactive reservations so the previous roster can be restored exactly.
    The normal install path never reads a map from a package or manifest.
    """
    from dsfforza.build import car_manager, dsfcar

    try:
        ids = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise InstallError(f"Invalid roster ID file {path}") from exc
    if not isinstance(ids, dict) or not {p.stem for p in files}.issubset(ids):
        raise InstallError("The roster ID map must cover every package")
    available = (
        set(car_manager.id_order())
        - car_manager.reserved_ids()
        - car_manager.read_archive_ids(game / car_manager.ARCHIVE)
    )
    if any(
        not dsfcar.KEY.fullmatch(key) or type(value) is not int or value not in available for key, value in ids.items()
    ):
        raise InstallError("Invalid package key or unavailable roster ID")
    if len(set(ids.values())) != len(ids) or len({k.casefold() for k in ids}) != len(ids):
        raise InstallError("Duplicate roster ID or case-insensitive key")
    return ids


def _disabled_car_keys(game: Path) -> set[str]:
    """Package keys currently disabled in `manager.json`, or empty when none/unreadable."""
    from dsfforza.build import car_manager

    state_path = Path(game) / car_manager.CARS_DIR / car_manager.STATE
    if not state_path.is_file():
        return set()
    try:
        cars = json.loads(state_path.read_text(encoding="utf-8")).get("cars")
    except (OSError, ValueError, AttributeError):
        return set()
    if not isinstance(cars, dict):
        return set()
    return {key for key, entry in cars.items() if isinstance(entry, dict) and entry.get("enabled") is False}


def _install_car_packages(
    game: Path,
    package_files: list[Path],
    *,
    roster_ids: dict[str, int] | None = None,
    compact: Path | None = None,
    disabled_keys: set[str] | frozenset[str] = frozenset(),
    log=print,
) -> None:
    from dsfforza.build import car_manager

    package_files = car_manager.order_install_packages(package_files)
    folders = sorted({p.parent for p in package_files})
    if len(folders) != 1:
        raise InstallError(f"the car packages are in more than one folder: {', '.join(map(str, folders))}")
    log(f"  car manager: {len(package_files)} packages from {folders[0]}")
    try:
        car_manager.refuse_old_layout(game)
        manager = car_manager.Manager(game, log=log)
        manager.require_gui_data()
        # resolve_plugin checked the whole roster before uninstall, and install_file
        # verified the plugin copy. Check the installed plugin here and each actual
        # manifest in _install_loaded, without opening every ZIP a third time.
        manager.require_plugin((), "install")

        with manager.batch(atomic=True):
            if roster_ids is not None:
                if manager.state["cars"]:
                    raise InstallError("Cannot replace ID reservations while cars are still installed")
                manager.state["ids"] = roster_ids.copy()
            if len(package_files) > 1 or compact is not None:
                _install_packages_parallel(manager, package_files, compact)
            else:
                for pkg in package_files:
                    manager.install(pkg)
            # Preserve disabled flags for overlapping keys across a forced desktop reinstall (#938).
            for key in sorted(disabled_keys):
                if key in manager.state["cars"]:
                    manager.set_enabled(key, enabled=False)
    except SystemExit as exc:
        raise InstallError(f"the car manager failed: {exc}") from exc


def _uninstall_car_packages(game: Path, *, log=print) -> None:
    from dsfforza.build import car_manager

    if not (Path(game) / "dsfcars").exists() and not (Path(game) / car_manager.LUA).exists():
        return
    try:
        car_manager.refuse_old_layout(game)
        manager = car_manager.Manager(game, log=log)
        manager.uninstall()
    except SystemExit as exc:
        raise InstallError(f"the car manager failed: {exc}") from exc


def _seed_merged_ids(game: Path, *, log=print) -> None:
    if not rel_path(game, MERGED_LUA[0]).is_file():
        return
    from dsfforza.build import car_manager

    log("  recording the merged install's car IDs for the packages (car_manager seed)")
    try:
        car_manager.refuse_old_layout(game)
        manager = car_manager.Manager(game, log=log)
        manager.require_gui_data()
        manager.seed()
    except SystemExit as exc:
        raise InstallError(f"car_manager seed failed: {exc}") from exc


def _remove_merged_lua(game: Path, *, log=print) -> None:
    for relative in MERGED_LUA:
        target = rel_path(game, relative)
        if target.is_file():
            target.unlink()
            log(f"  removed  {relative} (the merged install's)")


def _verify_car_packages(game: Path, *, log=print) -> list[str]:
    from dsfforza.build import car_manager

    manager = car_manager.Manager(game, log=log)
    problems = manager.verify()
    for line in problems:
        log(line)
    if problems:
        log(
            "  WARNING: car_manager verify found the problems above "
            "(they are not the migration's: it moves files as they are)"
        )
    return problems


# --- legacy rename (dsfforza -> dsfcars) ----------------------------------------------------


def is_legacy_install(game: Path) -> bool:
    """Whether `game` has any legacy `dsfforza` paths or an unfinished migration."""
    for relative in [old for old, _ in LEGACY_FOLDERS] + list(LEGACY_PLUGIN):
        if rel_path(game, relative).exists():
            return True
    manifest = read_manifest(game)
    return bool(manifest and manifest.get("migration") == "started")


def convert_legacy_path(relative: str) -> str:
    """Translate a recorded legacy `dsfforza` path to its `dsfcars` name."""
    if not relative:
        return relative
    norm = norm_rel(relative)
    if norm.lower() == LEGACY_LOG.lower():
        return "plugins\\dsfcars.log"
    for old, new in LEGACY_FOLDERS:
        if norm.lower() == old.lower():
            return new
        if norm.lower().startswith(old.lower() + "\\"):
            return new + norm[len(old) :]
    return norm


def move_legacy_folder(game: Path, old: str, new: str, *, log=print) -> None:
    """Move `<game>/<old>` to `<game>/<new>`, merging file-by-file if interrupted mid-move."""
    src = rel_path(game, old)
    dst = rel_path(game, new)
    if not src.is_dir():
        return
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        log(f"  moved    {old}\\ -> {new}\\")
        return
    files = sorted(p for p in src.rglob("*") if p.is_file())
    for file in files:
        relative = norm_rel(file.relative_to(src))
        target = rel_path(dst, relative)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            file.rename(target)
        elif sha256(target) == sha256(file):
            file.unlink()
        else:
            raise InstallError(
                f"{old}\\{relative} and {new}\\{relative} both exist and differ, so the migration stopped there. "
                f"Keep the right one in {new}\\, delete the other, and run --migrate again."
            )
    for folder in sorted((p for p in src.rglob("*") if p.is_dir()), key=lambda p: len(str(p)), reverse=True):
        folder.rmdir()
    src.rmdir()
    log(f"  moved    {old}\\ into {new}\\ ({len(files)} files)")


def update_legacy_record(game: Path, manifest: dict[str, Any]) -> None:
    """Rewrite legacy paths in `manifest` (and move matching backup files) to `dsfcars` names."""
    backup_dir = Path(game) / BACKUP_DIR
    legacy_plugin_lower = {p.lower() for p in LEGACY_PLUGIN}
    for entry in manifest.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        if path.lower() in legacy_plugin_lower:
            if not entry.get("done"):
                entry["done"] = "migrated"
            continue
        new_path = convert_legacy_path(path)
        if new_path == path:
            continue
        backup = str(entry.get("backup") or "")
        if backup:
            new_backup = convert_legacy_path(backup)
            src = rel_path(backup_dir, backup)
            dst = rel_path(backup_dir, new_backup)
            if src.exists() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.rename(dst)
            entry["backup"] = new_backup
        entry["path"] = new_path
    for key in ("runtime_files", "created_dirs"):
        converted = [convert_legacy_path(str(x)) for x in (manifest.get(key) or []) if x]
        manifest[key] = list(dict.fromkeys(converted))
    write_manifest(game, manifest)


def update_legacy_lists(game: Path, *, log=print) -> None:
    """Rewrite `dsfforza\\` paths in `cars.txt` and `redirect.txt` to `dsfcars\\`."""
    for relative in ("dsfcars\\cars\\cars.txt", "dsfcars\\generated\\redirect.txt"):
        path = rel_path(game, relative)
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new_text = _LIST_RENAME_RE.sub(r"\g<1>dsfcars\\", text)
        if new_text == text:
            continue
        _atomic_write_text(path, new_text)
        log(f"  updated  {relative} (paths under dsfcars\\)")


def migrate_legacy(
    game: Path,
    *,
    asi_file: Path | None = None,
    ini_text: str | None = None,
    data_only: bool = False,
    repo: Path = REPO,
    log=print,
) -> None:
    """Move a pre-rename `dsfforza` install to `dsfcars` names; every car keeps its ID."""
    log("Moving the install from before the rename (dsfforza) to dsfcars; every car keeps its ID:")
    # 1. Record and backup folder first; "started" stays until step 5 completes.
    move_legacy_folder(game, "dsfforza-backup", BACKUP_DIR, log=log)
    manifest = read_manifest(game)
    if manifest is not None:
        manifest["migration"] = "started"
        update_legacy_record(game, manifest)
    # 2. Remove the old plugin before the new one is placed.
    for relative in (*LEGACY_PLUGIN, LEGACY_LOG):
        target = rel_path(game, relative)
        if not target.exists():
            continue
        if not remove_file_retry(target):
            raise InstallError(f"could not delete {relative} (in use?); close the game and run this again")
        log(f"  removed  {relative}")
    # 3-4. Car manager files and Lua folder.
    move_legacy_folder(game, "dsfforza", "dsfcars", log=log)
    update_legacy_lists(game, log=log)
    move_legacy_folder(game, "Common\\UserLuaScripts\\dsfforza", "Common\\UserLuaScripts\\dsfcars", log=log)
    if manifest is None:
        log("  no install record (dsfcars-backup\\install.json): the old plugin is removed and the files are moved;")
        log("  run an install (--force) to put in the plugin and the Lua.")
        return
    if data_only or not installed(manifest):
        manifest["migration"] = "data"
        write_manifest(game, manifest)
        return
    # 5. Install this checkout's plugin and Lua into the same record.
    if asi_file is None or ini_text is None:
        raise InstallError("migrate_legacy requires asi_file and ini_text when data_only=False")
    manifest.setdefault("entries", [])
    writer = ManifestWriter(game, manifest, log=log)
    lua_dir = Path(repo) / "tools" / "game" / "lua"
    try:
        writer.update_file(asi_file, "plugins\\dsfcars.asi")
        writer.update_text(ini_text, "plugins\\dsfcars.ini")
        bootstrap = rel_path(game, "Common\\UserLuaScripts\\bootstrap.lua")
        if not bootstrap.is_file() or is_our_bootstrap(bootstrap):
            writer.update_file(lua_dir / "player" / "bootstrap.lua", "Common\\UserLuaScripts\\bootstrap.lua")
        else:
            log(
                "  WARNING: Common\\UserLuaScripts\\bootstrap.lua is another mod's now, left as it is. "
                "If it opens dsfforza\\register.lua, change that to dsfcars\\register.lua (INSTALL.md), "
                "or install again with --force."
            )
        writer.update_file(lua_dir / "dsfcars" / "register.lua", "Common\\UserLuaScripts\\dsfcars\\register.lua")
        manifest["migration"] = "done"
    finally:
        write_manifest(game, manifest)
    log("  migrated: the plugin, the Lua and the car manager's files have their dsfcars names")


def migrate_command(
    game: Path,
    *,
    asi_path: Path | None = None,
    dry_run: bool = False,
    check_running: bool = True,
    repo: Path = REPO,
    log=print,
) -> None:
    """Standalone `--migrate`: rename an old `dsfforza` install to `dsfcars` and verify it."""
    game_dir = resolve_game(game)
    if check_running and game_running(game_dir):
        raise InstallError("Driver.exe is running from this folder; close the game first.")
    if not is_legacy_install(game_dir):
        log(f"Nothing to migrate: {game_dir} has no install of the old names (dsfforza).")
        return
    asi_file, ini_text = resolve_plugin(asi_path, repo=repo)
    if dry_run:
        log(f"[dry-run] would migrate legacy dsfforza install in {game_dir} using {asi_file}")
        return
    migrate_legacy(game_dir, asi_file=asi_file, ini_text=ini_text, repo=repo, log=log)
    if (game_dir / "dsfcars" / "cars" / "manager.json").is_file():
        _verify_car_packages(game_dir, log=log)
    log(f"Done. Start the game as usual. Uninstall: uv run dsff install --uninstall --game '{game_dir}'")


# --- uninstall & leftover backups -----------------------------------------------------------


def _restore_entry(game: Path, backup_dir: Path, entry: dict[str, Any], *, log=print) -> tuple[str | None, bool]:
    """Undo a single manifest entry. Returns `(done_state, had_problem)`."""
    rel_str = str(entry.get("path") or "")
    action = entry.get("action")
    target = rel_path(game, rel_str)
    if action == "replaced":
        orig_hash = entry.get("original_sha256")
        backup = rel_path(backup_dir, str(entry.get("backup") or ""))
        if target.is_file() and sha256(target) == orig_hash:
            log(f"  original {rel_str} (already restored)")
            return "restored", False
        if not backup.is_file():
            log(f"  MISSING backup for {rel_str}, and the game file is not the original")
            return None, True
        if sha256(backup) != orig_hash:
            log(f"  backup of {rel_str} is damaged; left as is")
            return None, True
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_file(backup, target)
        if sha256(target) != orig_hash:
            log(f"  restore of {rel_str} FAILED (hash)")
            return None, True
        log(f"  restored {rel_str} (SHA-256 matches the original)")
        return "restored", False
    if action == "created":
        if not target.exists():
            log(f"  already gone {rel_str}")
            return "gone", False
        inst_hash = entry.get("installed_sha256")
        if inst_hash and sha256(target) != inst_hash:
            log(f"  kept {rel_str}: it changed since the install (yours now)")
            return "kept", False
        _unlink_force(target)
        log(f"  removed  {rel_str}")
        return "removed", False
    return None, False


def _cleanup_runtime_and_dirs(game_dir: Path, manifest: dict[str, Any], *, log=print) -> None:
    """Remove runtime logs and any now-empty directories created at install."""
    for relative in manifest.get("runtime_files") or []:
        if not relative:
            continue
        full = rel_path(game_dir, str(relative))
        if full.is_file():
            _unlink_force(full)
            log(f"  removed  {relative} (runtime log)")
    for folder in manifest.get("created_dirs") or []:
        if not folder:
            continue
        full = rel_path(game_dir, str(folder))
        if full.is_dir() and not any(full.iterdir()):
            full.rmdir()
            log(f"  removed  {folder}\\")


def _finalize_uninstall(
    game_dir: Path,
    manifest: dict[str, Any],
    backup_dir: Path,
    mpath: Path,
    *,
    keep_backup: bool,
    log=print,
) -> None:
    manifest["state"] = "uninstalled"
    manifest["uninstalled"] = now_iso()
    write_manifest(game_dir, manifest)
    if keep_backup:
        log(f"Uninstalled; every replaced file matches its original SHA-256. Backup kept in {backup_dir}.")
    elif remove_backup_folder(backup_dir, mpath, log=log):
        log("Uninstalled; every replaced file matches its original SHA-256. Backup folder removed.")
    else:
        log("Uninstalled; every replaced file matches its original SHA-256 (see the warning about the backup folder).")


def uninstall_game(
    game: Path,
    *,
    keep_backup: bool = False,
    dry_run: bool = False,
    check_running: bool = True,
    log=print,
) -> None:
    """Undo a recorded install (packages or merged), restoring replaced files from backups."""
    game_dir = resolve_game(game)
    if check_running and game_running(game_dir):
        raise InstallError("Driver.exe is running from this folder; close the game first.")
    if is_legacy_install(game_dir):
        if dry_run:
            log(f"[dry-run] would move legacy dsfforza files in {game_dir} before uninstalling")
        else:
            migrate_legacy(game_dir, data_only=True, log=log)
    backup_dir = game_dir / BACKUP_DIR
    mpath = manifest_path(game_dir)
    manifest = read_install_record(game_dir, strict=True) if dry_run else read_manifest(game_dir)
    if not installed(manifest):
        log(f"Nothing to uninstall (no install recorded in {mpath}).")
        if backup_dir.is_dir() and not keep_backup and not dry_run:
            log(f"  removing the leftover {backup_dir}")
            remove_backup_folder(backup_dir, mpath, log=log)
        return
    if dry_run:
        entries = [e for e in (manifest.get("entries") or []) if isinstance(e, dict) and not e.get("done")]
        log(f"[dry-run] would uninstall {len(entries)} recorded file(s) from {game_dir}")
        return
    if manifest.get("packages"):
        _uninstall_car_packages(game_dir, log=log)
    problems = 0
    for entry in reversed(manifest.get("entries") or []):
        if not isinstance(entry, dict) or entry.get("done"):
            continue
        done, bad = _restore_entry(game_dir, backup_dir, entry, log=log)
        if bad:
            problems += 1
        if done:
            entry["done"] = done
            write_manifest(game_dir, manifest)
    _cleanup_runtime_and_dirs(game_dir, manifest, log=log)
    if problems:
        raise InstallError(
            f"{problems} file(s) could not be restored; the backup in {backup_dir} is kept. "
            "Run --uninstall again after fixing it."
        )
    _finalize_uninstall(game_dir, manifest, backup_dir, mpath, keep_backup=keep_backup, log=log)


def resolve_leftover_backup(game: Path, *, force: bool = False, log=print) -> None:
    """Handle a backup folder with no active install in place."""
    backup_dir = Path(game) / BACKUP_DIR
    if not backup_dir.is_dir():
        return
    log(f"Found {backup_dir} without an install in place:")
    for file in sorted(p for p in backup_dir.rglob("*") if p.is_file()):
        relative = norm_rel(file.relative_to(backup_dir))
        if relative.lower().startswith("install") and ".json" in relative.lower():
            continue
        target = rel_path(game, relative)
        vanilla = VANILLA_HASHES.get(relative)
        backup_hash = sha256(file)
        game_hash = sha256(target) if target.is_file() else None
        if game_hash == backup_hash:
            log(f"  {relative} = the game's file")
        elif vanilla and game_hash == vanilla:
            log(f"  {relative} : the game's file is vanilla (backup differs; not needed)")
        elif vanilla and backup_hash == vanilla:
            if not force:
                raise InstallError(
                    f"{relative} in the game is not vanilla, but {backup_dir} holds the vanilla file. "
                    "Add --force to put it back, or copy it back yourself."
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            if sha256(target) != vanilla:
                raise InstallError(f"could not restore {relative} from the leftover backup")
            log(f"  restored {relative} from the leftover backup (--force)")
        else:
            log(
                f"  {relative} : differs from the game's file and isn't a known vanilla file; left in the backup folder"
            )
    mpath = manifest_path(game)
    if mpath.is_file():
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        mpath.replace(mpath.with_name(f"{mpath.name}.{stamp}.old"))


# --- status ---------------------------------------------------------------------------------


def _archive_state(game: Path, manifest: dict[str, Any] | None) -> str:
    archive = game / "Install" / "dngvehicles.sp"
    if not archive.is_file():
        return "missing"
    digest = sha256(archive)
    if digest == VANILLA_ARCHIVE_SHA256:
        return "vanilla 1.04"
    if manifest:
        for entry in manifest.get("entries") or []:
            if (
                isinstance(entry, dict)
                and entry.get("path") == "Install\\dngvehicles.sp"
                and entry.get("installed_sha256") == digest
            ):
                return "a merged build (as installed)"
    return "unknown (not the 1.04 vanilla archive)"


def _log_runtime_status(game_dir: Path, *, vc_check, loader_check, log) -> None:
    loader = loader_check(game_dir) or "none found"
    log(f"ASI loader: {loader}")
    asi_path = game_dir / "plugins" / "dsfcars.asi"
    has_bootstrap = plugin_has_lua_bootstrap(asi_path)
    has_hook = (game_dir / "plugins" / "DriverNGHook.asi").is_file()
    if asi_path.is_file():
        asi_log = game_dir / "plugins" / "dsfcars.log"
        if asi_log.is_file():
            mtime = datetime.datetime.fromtimestamp(asi_log.stat().st_mtime).isoformat(timespec="seconds")
            last = f"; plugins\\dsfcars.log from {mtime}"
        else:
            last = "; no plugins\\dsfcars.log yet (game not started since)"
        boot_note = " (built-in Lua bootstrap)" if has_bootstrap and not has_hook else ""
        log(f"dsfcars.asi: present{boot_note}{last}")
    for relative in LEGACY_PLUGIN:
        if rel_path(game_dir, relative).is_file():
            log(f"{relative}: present (the old name; --migrate removes it)")
    if vc_check():
        vc_state = "present"
    elif has_hook or not has_bootstrap:
        vc_state = "missing"
    else:
        vc_state = "not installed (not needed)"
    log(f"VC++ x86 runtime: {vc_state}")


def show_status(
    game: Path,
    *,
    vc_check=vc_runtime_x86,
    loader_check=find_asi_loader,
    log=print,
) -> None:
    """Print the current install state of `game`."""
    game_dir = resolve_game(game)
    manifest = read_install_record(game_dir)
    legacy = is_legacy_install(game_dir)
    log(f"Game:      {game_dir}")
    log(f"Archive:   {_archive_state(game_dir, manifest)}")
    if not installed(manifest):
        backup_dir = game_dir / BACKUP_DIR
        note = (
            f" (a leftover {backup_dir} is there; the next install or --uninstall clears it)"
            if backup_dir.is_dir()
            else ""
        )
        log(f"dsfcars:   not installed{note}")
        if legacy:
            log("Old names: parts of an install from before the rename (dsfforza); --migrate moves them")
        return
    state = manifest.get("state") or "installed"
    cars = [c for c in (manifest.get("cars") or []) if c]
    if manifest.get("packages"):
        log(
            f"dsfcars:   {state} {manifest.get('installed')} ({len(cars)} car packages; "
            f"IDs: uv run dsff car_manager --game '{game_dir}' status)"
        )
    else:
        log(
            f"dsfcars:   {state} {manifest.get('installed')}, merged ({len(cars)} cars, IDs {manifest.get('ids')}); "
            "the next install moves them to car packages on the same IDs"
        )
    if legacy:
        log(
            "Old names: an install from before the rename to dsfcars (dsfforza\\, plugins\\dsfforza.asi, "
            "dsfforza-backup\\). --migrate moves it, as the next install or --uninstall does first; "
            "every car keeps its ID."
        )
    for entry in manifest.get("entries") or []:
        if not isinstance(entry, dict) or entry.get("done") == "migrated":
            continue
        target = rel_path(game_dir, str(entry.get("path") or ""))
        if not target.is_file():
            now = "missing"
        elif sha256(target) == entry.get("installed_sha256"):
            now = "as installed"
        else:
            now = "CHANGED since install"
        log(f"  {entry.get('action') or ''!s:<8} {entry.get('path') or ''!s:<50} {now}")
    _log_runtime_status(game_dir, vc_check=vc_check, loader_check=loader_check, log=log)


# --- install --------------------------------------------------------------------------------


@dataclass
class InstallOptions:
    """Inputs for `install_build`."""

    game: Path
    build: Path
    asi_path: Path | None = None
    hook_archive: Path | None = None
    asi_loader: Path | None = None
    download: bool = False
    skip_hook: bool = False
    write_profile: bool = False
    force: bool = False
    dry_run: bool = False
    check_running: bool = True
    repo: Path = REPO
    roster_ids: Path | None = None
    compress_cars: bool = False


def _check_foreign_bootstrap_before(
    game: Path,
    existing: dict[str, Any] | None,
    our_bootstrap_sha: str,
    *,
    force: bool,
) -> set[str]:
    """Verify no foreign bootstrap blocks install; return lowercase paths created by `existing`."""
    ours: set[str] = set()
    foreign = False
    bootstrap = rel_path(game, "Common\\UserLuaScripts\\bootstrap.lua")
    if installed(existing):
        for entry in existing.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("path") or "")
            if entry.get("action") == "created":
                ours.add(path.lower())
            elif path == "Common\\UserLuaScripts\\bootstrap.lua" and entry.get("original_sha256") != our_bootstrap_sha:
                foreign = True
    elif bootstrap.is_file():
        foreign = sha256(bootstrap) != our_bootstrap_sha
    if foreign and not force:
        raise InstallError(
            "Common\\UserLuaScripts\\bootstrap.lua belongs to another mod. Add --force to replace it: "
            "it is backed up and restored by --uninstall, and ours runs it first, so that mod still loads."
        )
    return ours


def _prepare_hook_prereqs(
    game: Path,
    opts: InstallOptions,
    ours: set[str],
    *,
    has_lua_bootstrap: bool = False,
    vc_check,
    loader_check,
    log,
) -> tuple[Path | None, Path | None]:
    """Validate VC++ runtime, ASI loader and DriverNGHook before modifying `game`."""
    if opts.skip_hook:
        return None, None
    loader_now = loader_check(game)
    loader_stays = bool(loader_now) and loader_now.lower() not in ours
    hook_stays = (game / "plugins" / "DriverNGHook.asi").is_file() and "plugins\\drivernghook.asi" not in ours
    if has_lua_bootstrap:
        if hook_stays and not vc_check():
            log(
                "  WARNING: pre-existing plugins\\DriverNGHook.asi needs the Microsoft Visual C++ 2015-2022 "
                f"Redistributable (x86): {VC_REDIST_URL}"
            )
    elif not vc_check():
        raise InstallError(
            "DriverNGHook needs the Microsoft Visual C++ 2015-2022 Redistributable (x86, 32-bit; the game is "
            f"32-bit, so the x64 one is not enough). Install it from {VC_REDIST_URL} and run this again."
        )
    if not loader_stays and not opts.asi_loader and not opts.download:
        from dsfforza.build import thirdparty

        if not thirdparty.ready("asi-loader", repo=opts.repo):
            # Raises the standard descriptive InstallError without modifying anything.
            get_asi_loader_dll(None, download=False, repo=opts.repo, log=log)
    if not has_lua_bootstrap and not hook_stays:
        return get_hook_dir(opts.hook_archive, download=opts.download, repo=opts.repo, log=log)
    return None, None


def _handle_previous_install(
    game: Path,
    opts: InstallOptions,
    asi_file: Path,
    ini_text: str,
    *,
    log,
) -> set[str]:
    """Migrate legacy names, uninstall merged or forced previous installs, and clear leftovers.

    Returns the set of previously disabled package keys when replacing an existing package
    install with `--force`, so overlapping cars keep their disabled state (#938). Explicit
    uninstalls and non-package upgrades return an empty set.
    """
    migrated = False
    if is_legacy_install(game):
        migrate_legacy(game, asi_file=asi_file, ini_text=ini_text, repo=opts.repo, log=log)
        migrated = True
    existing = read_manifest(game)
    disabled_keys: set[str] = set()
    if installed(existing):
        earlier = [c for c in (existing.get("cars") or []) if c]
        if not existing.get("packages"):
            log(
                f"Moving the merged install of {len(earlier)} cars to car packages: "
                "its IDs are kept (the save's flags are per ID), then it is removed."
            )
            _seed_merged_ids(game, log=log)
        elif not opts.force:
            note = " It was moved to the dsfcars names above (the same cars, on their IDs)." if migrated else ""
            raise InstallError(
                f"dsfcars is already installed ({manifest_path(game)}).{note} "
                "Run --uninstall first, or add --force to reinstall."
            )
        else:
            disabled_keys = _disabled_car_keys(game)
            preview = ", ".join(earlier[:6]) + (", ..." if len(earlier) > 6 else "")
            log(
                f"Removing the earlier install first (--force): its {len(earlier)} cars ({preview}) "
                "are replaced by this build's, not added to."
            )
            log("  To have several cars, install them in one build: uv run dsff install --car A --car B.")
        uninstall_game(game, check_running=False, log=log)
    else:
        _seed_merged_ids(game, log=log)
    _remove_merged_lua(game, log=log)
    resolve_leftover_backup(game, force=opts.force, log=log)
    return disabled_keys


def _rollback_failed_install(game: Path, *, log) -> None:
    """Best-effort rollback after an error midway through file/package installation."""
    log("Install failed; rolling back partial changes...")
    try:
        uninstall_game(game, check_running=False, log=log)
    except (InstallError, OSError) as err:
        log(f"  WARNING: rollback incomplete ({err}); run --uninstall to finish cleaning up.")


def _copy_hook_files(writer: ManifestWriter, hook_dir: Path) -> None:
    hook_plugins = (hook_dir / "plugins").resolve()
    for file in sorted(p for p in hook_plugins.rglob("*") if p.is_file()):
        relative = "plugins\\" + norm_rel(file.relative_to(hook_plugins))
        writer.install_file(file, relative)


def _check_chain_bootstrap(bootstrap_target: Path, lua_dir: Path, *, force: bool) -> bool:
    """Return True if an existing foreign bootstrap.lua should be chained; raise if --force is missing."""
    our_bootstrap_sha = sha256(lua_dir / "player" / "bootstrap.lua")
    if not bootstrap_target.is_file() or sha256(bootstrap_target) == our_bootstrap_sha:
        return False
    if not force:
        raise InstallError(
            "Common\\UserLuaScripts\\bootstrap.lua belongs to another mod. Add --force to replace it: "
            "it is backed up and restored by --uninstall, and ours runs it first, so that mod still loads."
        )
    return not is_our_bootstrap(bootstrap_target)


def _install_hook_and_loader(
    writer: ManifestWriter,
    opts: InstallOptions,
    hook_dir: Path | None,
    loader: str | None,
    extra_tmps: list[Path],
    *,
    hook_installed: bool,
    has_lua_bootstrap: bool = False,
    log,
) -> None:
    if opts.skip_hook:
        return
    if not loader:
        dll, tmp = get_asi_loader_dll(opts.asi_loader, download=opts.download, repo=opts.repo, log=log)
        if tmp is not None:
            extra_tmps.append(tmp)
        writer.install_file(dll, "dinput8.dll")
    else:
        log(f"  ASI loader already present ({loader})")
    if has_lua_bootstrap:
        if hook_installed:
            log("  DriverNGHook already present (left as is; dsfcars.asi stands down)")
        else:
            log("  using dsfcars.asi built-in Lua bootstrapper (DriverNGHook not needed)")
    elif not hook_installed and hook_dir is not None:
        _copy_hook_files(writer, hook_dir)
    else:
        log("  DriverNGHook already present (left as is)")


def _apply_install(
    game: Path,
    opts: InstallOptions,
    package_files: list[Path],
    asi_file: Path,
    ini_text: str,
    hook_dir: Path | None,
    *,
    has_lua_bootstrap: bool = False,
    roster_ids: dict[str, int] | None = None,
    compact: Path | None = None,
    disabled_keys: set[str] | frozenset[str] = frozenset(),
    loader_check,
    log,
) -> dict[str, Any]:
    """Write the manifest, install hook/loader/plugin/Lua/packages, or roll back on error."""
    lua_dir = Path(opts.repo) / "tools" / "game" / "lua"
    bootstrap_target = rel_path(game, "Common\\UserLuaScripts\\bootstrap.lua")
    chain_bootstrap = _check_chain_bootstrap(bootstrap_target, lua_dir, force=opts.force)

    loader = loader_check(game)
    hook_installed = (game / "plugins" / "DriverNGHook.asi").is_file()
    extra_tmps: list[Path] = []
    if not opts.skip_hook and not has_lua_bootstrap and not hook_installed and hook_dir is None:
        hook_dir, tmp = get_hook_dir(opts.hook_archive, download=opts.download, repo=opts.repo, log=log)
        if tmp is not None:
            extra_tmps.append(tmp)

    log(f"Installing {len(package_files)} car packages into {game} (the car manager picks their IDs)")
    created_dirs: list[str] = []
    for folder in CREATED_DIR_CANDIDATES:
        if has_lua_bootstrap and folder == "plugins\\DriverNGHook":
            continue
        if not rel_path(game, folder).exists():
            created_dirs.insert(0, folder)

    manifest: dict[str, Any] = {
        "state": "installing",
        "installed": now_iso(),
        "build": str(Path(opts.build).resolve()),
        "ids": "",
        "cars": [p.stem for p in package_files],
        "entries": [],
        "created_dirs": created_dirs,
        "runtime_files": ["plugins\\dsfcars.log"],
        "packages": True,
    }
    write_manifest(game, manifest)
    writer = ManifestWriter(game, manifest, log=log)
    try:
        _install_hook_and_loader(
            writer,
            opts,
            hook_dir,
            loader,
            extra_tmps,
            hook_installed=hook_installed,
            has_lua_bootstrap=has_lua_bootstrap,
            log=log,
        )
        writer.install_file(asi_file, "plugins\\dsfcars.asi")
        writer.install_text(ini_text, "plugins\\dsfcars.ini")

        if chain_bootstrap:
            writer.install_file(bootstrap_target, "Common\\UserLuaScripts\\dsfcars\\chained-bootstrap.lua")
            log("  another mod's bootstrap.lua kept as dsfcars\\chained-bootstrap.lua; ours runs it first")
        writer.install_file(lua_dir / "player" / "bootstrap.lua", "Common\\UserLuaScripts\\bootstrap.lua")
        writer.install_file(lua_dir / "dsfcars" / "register.lua", "Common\\UserLuaScripts\\dsfcars\\register.lua")
        if opts.write_profile:
            writer.install_text(
                "-- written by dsff install\nreturn { register = { writeProfile = true } }\n",
                "Common\\UserLuaScripts\\dsfcars\\config.lua",
            )
        _install_car_packages(
            game,
            package_files,
            roster_ids=roster_ids,
            compact=compact,
            disabled_keys=disabled_keys,
            log=log,
        )
        manifest["state"] = "installed"
        write_manifest(game, manifest)
    except BaseException:
        write_manifest(game, manifest)
        _rollback_failed_install(game, log=log)
        raise
    finally:
        for tmp in extra_tmps:
            shutil.rmtree(tmp, ignore_errors=True)
    return manifest


def install_build(
    opts: InstallOptions,
    *,
    vc_check=vc_runtime_x86,
    loader_check=find_asi_loader,
    log=print,
) -> dict[str, Any] | None:
    """Install a finished `port_batch --packages` build into `opts.game`. Returns the written manifest (None on dry-run)."""
    game = resolve_game(opts.game)
    if opts.check_running and game_running(game):
        raise InstallError("Driver.exe is running from this folder; close the game first.")

    # Everything that can refuse the install runs before the game folder changes.
    package_files, _ = check_build_packages(opts.build)
    from dsfforza.build import car_manager

    package_files = car_manager.order_install_packages(package_files)
    compact = _compact_tool(game) if opts.compress_cars else None
    roster_ids = None
    if opts.roster_ids is not None:
        if not opts.force:
            raise InstallError("--roster-ids replaces all reservations and requires --force")
        roster_ids = _roster_ids(opts.roster_ids, package_files, game)
        log(f"Replacing the ID map with {len(roster_ids)} reservations. Save flags follow IDs.")
    asi_file, ini_text = resolve_plugin(opts.asi_path, package_files, repo=opts.repo)
    _check_install_ids(game, package_files, asi_file, roster_ids)
    has_lua_bootstrap = plugin_has_lua_bootstrap(asi_file)
    existing = read_install_record(game, strict=True)
    our_bootstrap_sha = sha256(Path(opts.repo) / "tools" / "game" / "lua" / "player" / "bootstrap.lua")
    ours = _check_foreign_bootstrap_before(game, existing, our_bootstrap_sha, force=opts.force)

    hook_dir: Path | None = None
    hook_tmp: Path | None = None
    try:
        hook_dir, hook_tmp = _prepare_hook_prereqs(
            game,
            opts,
            ours,
            has_lua_bootstrap=has_lua_bootstrap,
            vc_check=vc_check,
            loader_check=loader_check,
            log=log,
        )
        if opts.dry_run:
            log(f"[dry-run] would install {len(package_files)} car packages into {game} using {asi_file}")
            return None
        disabled_keys = _handle_previous_install(game, opts, asi_file, ini_text, log=log)
        manifest = _apply_install(
            game,
            opts,
            package_files,
            asi_file,
            ini_text,
            hook_dir,
            has_lua_bootstrap=has_lua_bootstrap,
            roster_ids=roster_ids,
            compact=compact,
            disabled_keys=disabled_keys,
            loader_check=loader_check,
            log=log,
        )
    finally:
        if hook_tmp is not None:
            shutil.rmtree(hook_tmp, ignore_errors=True)

    # Warn if a kept/modified third-party DriverNGHook.asi survived uninstall without VC++ x86.
    if (
        not opts.skip_hook
        and not vc_check()
        and (
            not has_lua_bootstrap
            or ((game / "plugins" / "DriverNGHook.asi").is_file() and "plugins\\drivernghook.asi" in ours)
        )
    ):
        log(f"WARNING: DriverNGHook.asi needs the VC++ x86 runtime: {VC_REDIST_URL}")
    log(f"Done. Start the game as usual. Uninstall: uv run dsff install --uninstall --game '{game}'")
    return manifest


# --- CLI (invoked by the thin tools/install.ps1 shim) ---------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Game-folder install/status/uninstall/migrate operations.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inst = sub.add_parser("install", help="install a finished port_batch build")
    p_inst.add_argument("--game", type=Path, required=True)
    p_inst.add_argument("--build", type=Path, required=True)
    p_inst.add_argument("--asi", type=Path)
    p_inst.add_argument("--hook-archive", type=Path)
    p_inst.add_argument("--asi-loader", type=Path)
    p_inst.add_argument("--download", action="store_true")
    p_inst.add_argument("--skip-hook", action="store_true")
    p_inst.add_argument("--write-profile", action="store_true")
    p_inst.add_argument(
        "--roster-ids",
        type=Path,
        help="Explicit JSON key-to-ID map replacing all reservations with --force. Save flags follow IDs.",
    )
    p_inst.add_argument(
        "--compress-cars", action="store_true", help="Apply Windows XPRESS8K compression to each staged car.sp"
    )
    p_inst.add_argument("--force", action="store_true")
    p_inst.add_argument("--dry-run", action="store_true")

    p_stat = sub.add_parser("status", help="show what is installed")
    p_stat.add_argument("--game", type=Path, required=True)

    p_un = sub.add_parser("uninstall", help="restore the game folder")
    p_un.add_argument("--game", type=Path, required=True)
    p_un.add_argument("--keep-backup", action="store_true")
    p_un.add_argument("--dry-run", action="store_true")

    p_mig = sub.add_parser("migrate", help="move a pre-rename dsfforza install to dsfcars")
    p_mig.add_argument("--game", type=Path, required=True)
    p_mig.add_argument("--asi", type=Path)
    p_mig.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.cmd == "status":
            show_status(args.game)
        elif args.cmd == "uninstall":
            uninstall_game(args.game, keep_backup=args.keep_backup, dry_run=args.dry_run)
        elif args.cmd == "migrate":
            migrate_command(args.game, asi_path=args.asi, dry_run=args.dry_run)
        else:
            opts = InstallOptions(
                game=args.game,
                build=args.build,
                asi_path=args.asi,
                hook_archive=args.hook_archive,
                asi_loader=args.asi_loader,
                download=args.download,
                skip_hook=args.skip_hook,
                write_profile=args.write_profile,
                roster_ids=args.roster_ids,
                compress_cars=args.compress_cars,
                force=args.force,
                dry_run=args.dry_run,
            )
            install_build(opts)
    except (InstallError, OSError, zipfile.BadZipFile) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # PowerShell redirects output through the local code page. A display name
    # such as CITROËN must not abort a package transaction during logging.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
