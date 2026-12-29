"""The release zip: the code, the prebuilt dsfcars.asi and dsff_accel.dll, and the install.cmd launcher.

    uv run dsff package --asi out/asi/dsfcars.asi --version v1.2.0 --out dist

.github/workflows/release.yml runs this after building the plugin and native accelerator.
The zip holds the git-tracked files a player's install needs (the Python package,
pyproject.toml and uv.lock, tools/install.ps1, the registration Lua, the car lists,
the launcher) plus:

    plugin/dsfcars.asi, plugin/dsfcars.ini, plugin/dsfcars.build.json, plugin/LICENSE.zstd
    plugin/dsff_accel.dll, plugin/dsff_accel.build.json
    assets/PUT-YOUR-FORZA-ISOS-HERE.txt

Nothing from the game or Forza, and no third-party binaries: DriverNGHook, the ASI
loader and vgmstream are downloaded at install time, pinned by version and SHA-256
(src/dsfforza/build/thirdparty.py). `uv run dsff install` in the unzipped folder uses
plugin/dsfcars.asi and plugin/dsff_accel.dll (src/dsfforza/build/install.py).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import zipfile
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import _fs

FILES = (
    "install.cmd",
    "cars.cmd",
    "README.md",
    "INSTALL.md",
    "LICENSE",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "tools/install.ps1",
    "tools/asi/dsfcars.ini",
    "tools/asi/src/LICENSE.zstd",
    "tools/game/lua/player/bootstrap.lua",
    "tools/game/lua/dsfcars/register.lua",
    "research/forza-roster.tsv",
    "research/vehicles.tsv",
)
FOLDERS = ("src/dsfforza/", "tools/batches/", "tools/release/")
# Never in a release, whatever is tracked: game and Forza data, captures, binaries.
REFUSED = (".iso", ".sp", ".fchunk", ".slt", ".xex", ".dat", ".exe", ".dll", ".7z", ".chnk", ".png", ".jpg")
ASSETS_NOTE = """Put your Forza disc images (Xbox 360 .iso files) in this folder:

- Forza Horizon (FH1)
- Forza Motorsport 4, disc 1 and disc 2

The file names don't matter. A car that is only on a disc you don't have is skipped.
Then run install.cmd in the folder above.
"""


def tracked(repo: Path = REPO) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def select(files: list[str]) -> list[str]:
    """The tracked files that go in the zip."""
    keep = [f for f in files if f in FILES or f.startswith(FOLDERS)]
    bad = [f for f in keep if f.lower().endswith(REFUSED)]
    if bad:
        raise SystemExit(f"refusing to package {', '.join(bad)}")
    missing = [f for f in FILES if f not in files]
    if missing:
        raise SystemExit(f"not tracked: {', '.join(missing)}")
    return sorted(keep)


def sha256(path: Path) -> str:
    return _fs.sha256_file(path).upper()


def commit(repo: Path = REPO) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _validate_accel(accel_path: Path, repo: Path) -> dict:
    """Validate an accelerator DLL and its dsff_accel.build.json stamp before bundling."""
    from dsfforza import _accel

    if not accel_path.is_file():
        raise SystemExit(f"{accel_path}: no accelerator DLL (build with tools\\accel\\build.ps1, or pass --no-accel)")
    probe = _accel.probe_dll(accel_path)
    if not probe.active:
        raise SystemExit(
            f"{accel_path}: cannot verify accelerator DLL ({probe.state}: {probe.detail}; "
            "build on 64-bit Windows with tools\\accel\\build.ps1, or pass --no-accel)"
        )
    accel_src = repo / "tools" / "accel"
    if not (accel_src / "src").is_dir():
        raise SystemExit(
            f"{accel_src}: accelerator source directory not found (cannot verify {accel_path}; pass --no-accel)"
        )
    sources = _accel.sources_digest(accel_src)
    state, detail = _accel.check_stamp(accel_path, sources, repo=repo, abi_ok=True)
    if state != "current":
        raise SystemExit(
            f"{accel_path}: accelerator build stamp is {state} ({detail}; "
            "rebuild with tools\\accel\\build.ps1, or pass --no-accel)"
        )
    stamp = _accel.read_stamp(accel_path)
    assert stamp is not None
    return {
        "sha256": str(stamp["sha256"]).upper(),
        "abi": int(stamp["abi"]),
        "sources": stamp["sources"],
    }


def build_zip(
    asi: Path,
    version: str,
    out_dir: Path,
    repo: Path = REPO,
    files: list[str] | None = None,
    accel: Path | None = None,
    *,
    no_accel: bool = False,
) -> Path:
    from dsfforza.build import install

    asi = Path(asi)
    if not asi.is_file():
        raise SystemExit(f"{asi}: no plugin (tools\\asi\\build.ps1)")
    accel_path: Path | None = None
    accel_stamp: dict | None = None
    if no_accel:
        print(
            "WARNING: packaging without dsff_accel.dll (--no-accel); players will convert ~5x slower in pure Python",
            file=sys.stderr,
        )
    else:
        accel_path = Path(accel) if accel is not None else (repo / "out" / "accel" / "dsff_accel.dll")
        accel_stamp = _validate_accel(accel_path, repo)
    files = select(tracked(repo) if files is None else files)
    name = f"driversf-forza-{version}"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{name}.zip"
    stamp = {
        "version": version,
        "commit": commit(repo),
        "sha256": sha256(asi),
        "sources": install.asi_sources_digest(repo / "tools" / "asi"),
    }
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            z.write(repo / f, f"{name}/{f}")
        z.write(asi, f"{name}/plugin/dsfcars.asi")
        z.write(repo / "tools" / "asi" / "dsfcars.ini", f"{name}/plugin/dsfcars.ini")
        z.write(repo / "tools" / "asi" / "src" / "LICENSE.zstd", f"{name}/plugin/LICENSE.zstd")
        if accel_path is not None and accel_stamp is not None:
            z.write(accel_path, f"{name}/plugin/dsff_accel.dll")
            z.writestr(
                f"{name}/plugin/dsff_accel.build.json",
                json.dumps({"version": version, "commit": stamp["commit"], **accel_stamp}, indent=1) + "\n",
            )
        z.writestr(f"{name}/plugin/dsfcars.build.json", json.dumps(stamp, indent=1) + "\n")
        z.writestr(f"{name}/assets/PUT-YOUR-FORZA-ISOS-HERE.txt", ASSETS_NOTE.replace("\n", "\r\n"))
        # The builder version a player's builds reuse cars by (builder_version.read: its first word).
        z.writestr(f"{name}/VERSION", f"{version} {stamp['commit']}\n")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__
    )
    parser.add_argument("--asi", type=Path, default=REPO / "out" / "asi" / "dsfcars.asi", help="the built plugin")
    accel_group = parser.add_mutually_exclusive_group()
    accel_group.add_argument(
        "--accel",
        type=Path,
        default=None,
        help="native x64 accelerator DLL (default: out/accel/dsff_accel.dll)",
    )
    accel_group.add_argument(
        "--no-accel",
        action="store_true",
        help="omit plugin/dsff_accel.dll from the zip (not recommended: players convert ~5x slower)",
    )
    parser.add_argument("--version", required=True, help="e.g. v1.2.0 (the tag) or a dev label")
    parser.add_argument("--out", type=Path, default=REPO / "dist", help="output folder (default: dist)")
    parser.add_argument("--list", action="store_true", help="print the files that would go in, and stop")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(select(tracked())))
        return 0
    target = build_zip(args.asi, args.version, args.out, accel=args.accel, no_accel=args.no_accel)
    with zipfile.ZipFile(target) as z:
        count = len(z.namelist())
    print(f"wrote {target} ({target.stat().st_size / 2**20:.1f} MiB, {count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
