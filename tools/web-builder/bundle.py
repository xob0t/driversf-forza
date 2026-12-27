"""Build the self-contained static web-builder bundle (`manifest.json`, `assets/`, and `web/`).

    uv run python tools/web-builder/bundle.py --out out/web-dist
    uv run python tools/web-builder/bundle.py --out dist/web-builder --version v0.4.0 --require-all
    uv run python tools/web-builder/bundle.py --out out/web-dist --serve 8080

Produces a static directory that can be served from GitHub Pages or any local HTTP server:
- copies all files from `web/` (when present) into `<out>/`;
- builds `<out>/assets/dsfforza.zip` with the Python package, data tables, Lua scripts,
  `tools/asi/dsfcars.ini`, and `VERSION` (refusing game/Forza/binary asset extensions);
- copies `tools/xma-wasm/decode.mjs` into `<out>/assets/decode.mjs` with its default
  module URL rewritten to `./xma_wasm.mjs`;
- copies `dsfcars.ini`, `bootstrap.lua`, and `register.lua` into `<out>/assets/`;
- copies prebuilt binaries (`dsfcars.asi`, `dsff_accel.so` + `dsff_accel.wasm.build.json`,
  `xma_wasm.{mjs,wasm}`) when present, or records `null` in `manifest.json` (with
  `--require-all`, fails loudly if any binary is missing).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import ClassVar

from dsfforza import REPO
from dsfforza.build import _fs, builder_version, dsfcar, install_ops, package, thirdparty

# Matches Pyodide 314.0.8 (tools/web-builder/run-car.mjs) and Emscripten 5.0.3
# (tools/accel/build-wasm.sh, tools/xma-wasm/build.sh).
PYODIDE_VERSION = "314.0.8"
PYODIDE_INDEX_URL = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"
PYODIDE_PLATFORM = "emscripten_5_0_3"

# Plugin capabilities required by web-built .dsfcar packages (subset of dsfcar.CAPABILITIES).
REQUIRED_CAPABILITIES = (
    "archive.packages",
    "archive.ids",
    "archive.gui_pictures",
    "lua.packages",
    "lua.bootstrap",
    "locale.strings",
    "hud.fonts",
    "hud.multi_emblem",
    "archive.lamp_shaders_v4",
    "archive.lamp_shaders_v5",
    "archive.decal_shaders_v1",
    "archive.trim_shaders_v1",
    "archive.dash_shaders_v1",
    "archive.rear_hubs_v1",
    "archive.vehicle_buffer_v1",
    "archive.vehicle_buffer_v2",
    "archive.dash_shaders_v2",
    "archive.dash_shaders_v3",
    "archive.wheel_shaders_v1",
    "archive.compressed_packages",
)

ZIP_FILES = (
    "research/forza-roster.tsv",
    "research/vehicles.tsv",
    "tools/asi/dsfcars.ini",
    "tools/web-builder/web_worker.py",
)
ZIP_FOLDERS = (
    "src/dsfforza/",
    "tools/batches/",
    "tools/game/lua/",
)
REFUSED = package.REFUSED

DECODE_MJS_SRC = "tools/xma-wasm/decode.mjs"
DECODE_MJS_REPO_IMPORT = "../../out/xma-wasm/xma_wasm.mjs"
DECODE_MJS_BUNDLE_IMPORT = "./xma_wasm.mjs"

STATIC_ASSETS = {
    "dsfcars_ini": ("tools/asi/dsfcars.ini", "dsfcars.ini"),
    "bootstrap_lua": ("tools/game/lua/player/bootstrap.lua", "bootstrap.lua"),
    "register_lua": ("tools/game/lua/dsfcars/register.lua", "register.lua"),
}

_SKIP_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}


def _is_skipped(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return any(p in _SKIP_NAMES for p in parts) or Path(rel_posix).suffix.lower() in _SKIP_SUFFIXES


def repo_files(repo: Path = REPO) -> list[str]:
    """List repo-relative POSIX paths for `dsfforza.zip` (git-tracked in a checkout, else disk walk)."""
    repo = Path(repo)
    if (repo / ".git").exists():
        return package.tracked(repo)
    found: set[str] = set()
    for rel in ZIP_FILES:
        if (repo / rel).is_file():
            found.add(rel)
    for folder in ZIP_FOLDERS:
        root = repo / folder.rstrip("/")
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                rel = path.relative_to(repo).as_posix()
                if not _is_skipped(rel):
                    found.add(rel)
    return sorted(found)


def select_zip_files(files: list[str]) -> list[str]:
    """Filter candidate repo paths for `dsfforza.zip`, refusing prohibited extensions."""
    keep = [f for f in files if (f in ZIP_FILES or f.startswith(ZIP_FOLDERS)) and not _is_skipped(f)]
    bad = [f for f in keep if f.lower().endswith(REFUSED)]
    if bad:
        raise SystemExit(f"refusing to bundle prohibited asset(s) in dsfforza.zip: {', '.join(bad)}")
    missing = [f for f in ZIP_FILES if f not in keep]
    if missing:
        raise SystemExit(f"missing required repo file(s) for dsfforza.zip: {', '.join(missing)}")
    return sorted(keep)


def _git_commit(repo: Path) -> str:
    if (repo / ".git").exists():
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=False)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    version_file = repo / builder_version.VERSION_FILE
    if version_file.is_file():
        words = version_file.read_text(encoding="utf-8").split()
        if len(words) >= 2:
            return words[1]
    return "unknown"


def resolve_version(repo: Path = REPO, version: str | None = None) -> tuple[str, str, str]:
    """Return `(version_label, builder_string, commit_sha)` for `manifest.json` and `VERSION`.

    `VERSION` in `dsfforza.zip` holds `<version_label> <commit_sha>`, so `builder_version.read()`
    inside Pyodide evaluates to `release <version_label>`, matching `manifest["builder"]`.
    """
    repo = Path(repo)
    commit_sha = _git_commit(repo)
    if version is not None:
        label = version.strip()
        if not label or any(ch.isspace() for ch in label):
            raise SystemExit(f"invalid --version {version!r}: expected a single non-empty token")
    else:
        bv = builder_version.read(repo)
        if bv and bv.startswith("git "):
            rest = bv[4:]
            dirty = builder_version.DIRTY if rest.endswith(builder_version.DIRTY) else ""
            sha = rest[: -len(builder_version.DIRTY)] if dirty else rest
            label = f"dev-{sha[:7]}{dirty}"
        elif bv and bv.startswith("release "):
            label = bv[8:].strip() or "dev"
        else:
            label = "dev"
    return label, f"release {label}", commit_sha


FH4_READER_REL = "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"


def _fh4_reader_bytes(fh4_reader: Path | None = None) -> bytes | None:
    """Return normalized LF bytes for an explicitly supplied, SHA-256-verified FH4 reader."""
    if fh4_reader is None:
        return None
    import hashlib

    from dsfforza.convert.fh4 import scene as fh4_scene

    candidate = Path(fh4_reader)
    if not candidate.is_file():
        raise SystemExit(f"missing --fh4-reader file: {candidate}")
    source = candidate.read_text(encoding="utf-8")
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    if digest != fh4_scene.READER:
        raise SystemExit(f"unexpected --fh4-reader SHA-256 {digest}; expected {fh4_scene.READER}")
    return source.encode("utf-8")


def build_dsfforza_zip(
    target: Path,
    version_label: str,
    commit_sha: str,
    *,
    repo: Path = REPO,
    files: list[str] | None = None,
    fh4_reader: Path | None = None,
) -> int:
    """Write `<target>` (`assets/dsfforza.zip`) with root-relative repo paths plus `VERSION`."""
    repo = Path(repo)
    selected = select_zip_files(repo_files(repo) if files is None else files)
    reader_bytes = _fh4_reader_bytes(fh4_reader)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as zf:
        for rel in selected:
            zf.write(repo / rel, rel)
        if reader_bytes is not None and FH4_READER_REL not in selected:
            zf.writestr(FH4_READER_REL, reader_bytes)
        zf.writestr(builder_version.VERSION_FILE, f"{version_label} {commit_sha}\n")
    return len(selected) + 1 + (1 if reader_bytes is not None and FH4_READER_REL not in selected else 0)


def write_bundled_decode_mjs(src: Path, dst: Path) -> None:
    """Copy `tools/xma-wasm/decode.mjs` and rewrite its default module path to `./xma_wasm.mjs`."""
    if not src.is_file():
        raise SystemExit(f"missing {src}")
    text = src.read_text(encoding="utf-8")
    if DECODE_MJS_REPO_IMPORT not in text:
        raise SystemExit(f"{src}: expected default module URL {DECODE_MJS_REPO_IMPORT!r} not found")
    rewritten = text.replace(DECODE_MJS_REPO_IMPORT, DECODE_MJS_BUNDLE_IMPORT)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(rewritten, encoding="utf-8", newline="\n")


def _copy_web_dir(web_dir: Path, out_dir: Path) -> int:
    if not web_dir.is_dir():
        return 0
    copied = 0
    for src in sorted(p for p in web_dir.rglob("*") if p.is_file()):
        rel = src.relative_to(web_dir).as_posix()
        if _is_skipped(rel):
            continue
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    return copied


def _check_missing_binaries(asi: Path, accel_so: Path, xma_dir: Path) -> list[str]:
    missing: list[str] = []
    if not asi.is_file():
        missing.append(f"dsfcars.asi ({asi})")
    if not accel_so.is_file():
        missing.append(f"dsff_accel.so ({accel_so})")
    accel_stamp = accel_so.with_name("dsff_accel.wasm.build.json")
    if not accel_stamp.is_file():
        missing.append(f"dsff_accel.wasm.build.json ({accel_stamp})")
    xma_mjs = xma_dir / "xma_wasm.mjs"
    xma_wasm = xma_dir / "xma_wasm.wasm"
    if not xma_mjs.is_file():
        missing.append(f"xma_wasm.mjs ({xma_mjs})")
    if not xma_wasm.is_file():
        missing.append(f"xma_wasm.wasm ({xma_wasm})")
    return missing


def _copy_optional_binaries(
    assets_dir: Path,
    *,
    asi: Path,
    accel_so: Path,
    xma_dir: Path,
) -> dict[str, str | None]:
    out: dict[str, str | None] = {
        "asi_download": None,
        "asi_sha256": None,
        "accel_so": None,
        "accel_stamp": None,
        "xma_mjs": None,
        "xma_wasm": None,
    }
    if asi.is_file():
        dst = assets_dir / "dsfcars.asi"
        shutil.copy2(asi, dst)
        out["asi_download"] = "assets/dsfcars.asi"
        out["asi_sha256"] = _fs.sha256_file(dst).upper()
    if accel_so.is_file():
        shutil.copy2(accel_so, assets_dir / "dsff_accel.so")
        out["accel_so"] = "assets/dsff_accel.so"
        stamp_src = accel_so.with_name("dsff_accel.wasm.build.json")
        if stamp_src.is_file():
            shutil.copy2(stamp_src, assets_dir / "dsff_accel.wasm.build.json")
            out["accel_stamp"] = "assets/dsff_accel.wasm.build.json"
    xma_mjs_src = xma_dir / "xma_wasm.mjs"
    xma_wasm_src = xma_dir / "xma_wasm.wasm"
    if xma_mjs_src.is_file() and xma_wasm_src.is_file():
        shutil.copy2(xma_mjs_src, assets_dir / "xma_wasm.mjs")
        shutil.copy2(xma_wasm_src, assets_dir / "xma_wasm.wasm")
        out["xma_mjs"] = "assets/xma_wasm.mjs"
        out["xma_wasm"] = "assets/xma_wasm.wasm"
    return out


def build_manifest(
    version_label: str,
    builder_str: str,
    binaries: dict[str, str | None],
) -> dict:
    """Construct `manifest.json` from repo constants and the bundled asset map."""
    unknown_caps = set(REQUIRED_CAPABILITIES) - dsfcar.CAPABILITIES
    if unknown_caps:
        raise SystemExit(f"unknown plugin capabilities: {', '.join(sorted(unknown_caps))}")
    dnghook = thirdparty.TOOLS["dnghook"]
    asi_loader = thirdparty.TOOLS["asi-loader"]
    return {
        "version": version_label,
        "builder": builder_str,
        "pyodide": {
            "version": PYODIDE_VERSION,
            "indexURL": PYODIDE_INDEX_URL,
            "platform": PYODIDE_PLATFORM,
        },
        "vanilla": {
            "dngvehicles_sha256": install_ops.VANILLA_ARCHIVE_SHA256,
        },
        "runtime": {
            "dsfcars_asi": {
                "path": "plugins/dsfcars.asi",
                "download": binaries["asi_download"],
                "sha256": binaries["asi_sha256"],
                "required_capabilities": list(REQUIRED_CAPABILITIES),
            },
            "dnghook": {
                "path": "plugins/DriverNGHook.asi",
                "version": dnghook.version,
                "url": dnghook.url,
                "archive_sha256": dnghook.sha256,
            },
            "asi_loader": {
                "names": list(install_ops.ASI_LOADER_NAMES),
                "version": asi_loader.version,
                "url": asi_loader.url,
                "archive_sha256": asi_loader.sha256,
            },
            "vc_redist_x86_url": install_ops.VC_REDIST_URL,
        },
        "assets": {
            "dsfforza_zip": "assets/dsfforza.zip",
            "accel_so": binaries["accel_so"],
            "accel_stamp": binaries["accel_stamp"],
            "xma_wasm": binaries["xma_wasm"],
            "xma_mjs": binaries["xma_mjs"],
            "xma_decode": "assets/decode.mjs",
            "dsfcars_ini": "assets/dsfcars.ini",
            "bootstrap_lua": "assets/bootstrap.lua",
            "register_lua": "assets/register.lua",
        },
    }


def build_bundle(
    out_dir: Path,
    *,
    repo: Path = REPO,
    version: str | None = None,
    asi: Path | None = None,
    accel_so: Path | None = None,
    xma_dir: Path | None = None,
    web_dir: Path | None = None,
    fh4_reader: Path | None = None,
    require_all: bool = False,
    files: list[str] | None = None,
) -> dict:
    """Assemble the static web-builder bundle in `out_dir` and return its manifest dict."""
    repo = Path(repo)
    out_dir = Path(out_dir)
    asi_path = Path(asi) if asi is not None else repo / "out" / "asi" / "dsfcars.asi"
    accel_path = Path(accel_so) if accel_so is not None else repo / "out" / "accel" / "dsff_accel.so"
    xma_path = Path(xma_dir) if xma_dir is not None else repo / "out" / "xma-wasm"
    web_path = Path(web_dir) if web_dir is not None else repo / "web"

    missing = _check_missing_binaries(asi_path, accel_path, xma_path)
    if require_all and missing:
        raise SystemExit(f"missing required bundle binaries (--require-all): {', '.join(missing)}")

    version_label, builder_str, commit_sha = resolve_version(repo, version)

    assets_dir = out_dir / "assets"
    if assets_dir.exists():
        shutil.rmtree(assets_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _copy_web_dir(web_path, out_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)

    build_dsfforza_zip(
        assets_dir / "dsfforza.zip",
        version_label,
        commit_sha,
        repo=repo,
        files=files,
        fh4_reader=fh4_reader,
    )
    write_bundled_decode_mjs(repo / DECODE_MJS_SRC, assets_dir / "decode.mjs")
    for rel_src, dst_name in STATIC_ASSETS.values():
        src = repo / rel_src
        if not src.is_file():
            raise SystemExit(f"missing required repo asset: {src}")
        shutil.copy2(src, assets_dir / dst_name)

    binaries = _copy_optional_binaries(assets_dir, asi=asi_path, accel_so=accel_path, xma_dir=xma_path)
    manifest = build_manifest(version_label, builder_str, binaries)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


class _BundleHTTPHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map: ClassVar[dict[str, str]] = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".wasm": "application/wasm",
        ".so": "application/wasm",
        ".zip": "application/zip",
        ".lua": "text/plain; charset=utf-8",
        ".ini": "text/plain; charset=utf-8",
    }


def serve_bundle(out_dir: Path, *, port: int = 8080, host: str = "127.0.0.1") -> int:
    """Serve `out_dir` locally with proper WASM/ESM MIME types until interrupted."""
    handler = functools.partial(_BundleHTTPHandler, directory=str(Path(out_dir).resolve()))
    with http.server.ThreadingHTTPServer((host, port), handler) as server:
        print(f"serving {out_dir} at http://{host}:{port}/ (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--out", type=Path, default=REPO / "out" / "web-dist", help="output directory")
    parser.add_argument("--version", default=None, help="release tag or version label (default: from git/VERSION)")
    parser.add_argument("--asi", type=Path, default=None, help="dsfcars.asi binary (default: out/asi/dsfcars.asi)")
    parser.add_argument(
        "--accel-so",
        type=Path,
        default=None,
        help="WASM accelerator module (default: out/accel/dsff_accel.so)",
    )
    parser.add_argument(
        "--xma-dir",
        type=Path,
        default=None,
        help="directory holding xma_wasm.{mjs,wasm} (default: out/xma-wasm)",
    )
    parser.add_argument("--web-dir", type=Path, default=None, help="static web app directory (default: web/)")
    parser.add_argument(
        "--fh4-reader",
        type=Path,
        default=None,
        help="pinned ForzaTech carbin_importer.py for FH4 support (default: auto-include from _ref if present)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--require-all",
        action="store_true",
        help="fail if any optional binary (dsfcars.asi, dsff_accel.so + stamp, xma_wasm) is missing",
    )
    mode.add_argument(
        "--allow-missing",
        action="store_true",
        help="allow missing optional binaries and record null in manifest.json (default)",
    )
    parser.add_argument(
        "--serve",
        nargs="?",
        const=8080,
        type=int,
        default=None,
        metavar="PORT",
        help="serve the bundled output on http://127.0.0.1:PORT (default 8080) after building",
    )
    args = parser.parse_args(argv)
    manifest = build_bundle(
        args.out,
        version=args.version,
        asi=args.asi,
        accel_so=args.accel_so,
        xma_dir=args.xma_dir,
        web_dir=args.web_dir,
        fh4_reader=args.fh4_reader,
        require_all=args.require_all,
    )
    zip_path = args.out / "assets" / "dsfforza.zip"
    with zipfile.ZipFile(zip_path) as zf:
        zip_count = len(zf.namelist())
    present = [
        name
        for name, val in (
            ("dsfcars.asi", manifest["runtime"]["dsfcars_asi"]["download"]),
            ("dsff_accel.so", manifest["assets"]["accel_so"]),
            ("xma_wasm", manifest["assets"]["xma_wasm"]),
        )
        if val is not None
    ]
    absent = [name for name in ("dsfcars.asi", "dsff_accel.so", "xma_wasm") if name not in present]
    print(
        f"bundled {args.out} ({manifest['version']}, {manifest['builder']}): "
        f"dsfforza.zip {zip_path.stat().st_size / 2**10:.1f} KiB ({zip_count} files), "
        f"binaries={present or ['none']}" + (f", omitted={absent}" if absent else "")
    )
    if args.serve is not None:
        return serve_bundle(args.out, port=args.serve)
    return 0


if __name__ == "__main__":
    sys.exit(main())
