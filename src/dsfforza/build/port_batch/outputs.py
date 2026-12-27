"""Write manifests, garage assets and staged car packages."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import time
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import _fs, builder_version, forza_roster
from dsfforza.build.pack_reuse import ARCHIVE, MERGE_PLAN
from dsfforza.build.port_batch.plan import DirectChunks
from dsfforza.build.port_batch.runtime import emit, render_jobs
from dsfforza.formats.chnk import ENTRY_LIMIT

_SHA256_CACHE: dict[tuple[str, int, int], str] = {}


def _sha256_file_cached(path: Path) -> str:
    """SHA-256 hex digest of `path`, cached in memory and on disk by `(path, size, mtime_ns)`."""
    resolved = os.path.normcase(str(path.resolve()))
    st = path.stat()
    key = (resolved, st.st_size, st.st_mtime_ns)
    hit = _SHA256_CACHE.get(key)
    if hit is not None:
        return hit
    cache_root = (
        Path(os.environ["DSFFORZA_CACHE_DIR"]) if os.environ.get("DSFFORZA_CACHE_DIR") else REPO / "out" / "cache"
    )
    cache_file = cache_root / "file-sha256.json"
    disk = _fs.read_json(cache_file)
    if isinstance(disk, dict):
        entry = disk.get(resolved)
        if (
            isinstance(entry, dict)
            and entry.get("size") == st.st_size
            and entry.get("mtime_ns") == st.st_mtime_ns
            and isinstance(entry.get("sha256"), str)
        ):
            _SHA256_CACHE[key] = entry["sha256"]
            return entry["sha256"]
    digest = _fs.sha256_file(path)
    _SHA256_CACHE[key] = digest
    if cache_root.is_dir():
        entries = dict(disk) if isinstance(disk, dict) else {}
        entries[resolved] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
        while len(entries) > 16:
            entries.pop(next(iter(entries)))
        with contextlib.suppress(OSError):
            _fs.write_atomic(cache_file, json.dumps(entries, indent=1, sort_keys=True), keep_if_locked=True)
    return digest


def write_manifest(
    args, dsf: Path, out_dir: Path, archive: Path, cars: list[dict], failed: list[dict], port_args, port_options
) -> Path:
    """dngvehicles.json (port_car's manifest format, plus "batch": the ID policy, the
    options and the failures) and dngvehicles.lua (port_car.lua_snippet). Returns the
    manifest's path."""
    from dsfforza.build import port_car

    host_free = bool(getattr(port_args, "host_free", False))
    manifest = {
        "archive": str(archive),
        "vanilla": str(dsf),
        "vanilla_sha256": _sha256_file_cached(dsf).upper(),
        "host": port_car.HOST_FREE_TEMPLATE_ID if host_free and port_args.host == "auto" else port_args.host,
        **({"host_free": True} if host_free else {}),
        "sound_host": port_args.sound_host,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "textures": port_args.textures,
        "renewed_uids": not port_args.share_host_uids,
        "cockpit": not port_args.no_cockpit,
        "cars": cars,
        "probe_ids": [c["spool_id"] for c in cars],
        "batch": {
            "id_policy": args.id_policy,
            "port_options": port_options,
            "failed": [{k: f.get(k) for k in ("media", "spool_id", "cause", "error")} for f in failed],
        },
    }
    manifest_path = out_dir / "dngvehicles.json"
    _fs.write_atomic(manifest_path, json.dumps(manifest, indent=1, default=str) + "\n")
    (out_dir / "dngvehicles.lua").write_text(port_car.lua_snippet(manifest), encoding="utf-8", newline="\n")
    return manifest_path


class _PictureWriter:
    """Minimal gui_assets.build cache sink when pack reuse is off (`pack is None`): never
    reuses earlier builds and writes no pack record, only saves each rendered picture's DDS
    to `<out>/pack/pictures/` so `--packages` (and later `car_package pack`) finds it."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def images(self) -> dict[str, object]:
        return {}

    def get(self, _car: dict, _extra: dict) -> None:
        return None

    def put(self, car: dict, _extra: dict, dds: bytes, _source: str) -> None:
        name = f"dsfforza_{car['media'].lower()}"
        path = self.folder / f"{name}.dds"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)  # maybe a hard link to an earlier build's
        path.write_bytes(dds)

    def keep_images(self, _images: dict[str, object]) -> None:
        pass


def build_gui(
    args,
    dsf: Path,
    out_dir: Path,
    archive: Path,
    manifest: Path,
    cars: list[dict],
    merged: dict,
    pack,
    timings: dict,
    *,
    on_pictures_ready=None,
) -> None:
    """--gui: gui.sp, Fonts.fchunk and hud.lua into out_dir/gui (gui_assets.build), the
    garage pictures drawn from the merged archive or, without it, from Shards. A failure
    leaves the build usable: it goes to timings["gui_error"] and an earlier gui/ is moved
    aside (move_stale_gui)."""
    from dsfforza.build import pack_reuse
    from dsfforza.game import gui_assets

    progress = getattr(args, "progress", None)
    t = time.time()
    emit(progress, "gui", cars=len(cars))

    def gui_log(text=""):
        print(text)
        emit(progress, "gui_log", text=str(text))

    # Without the merged archive the renders read each car's chunk directly alongside vanilla SSIC.
    shards = None if archive.is_file() else DirectChunks(dsf, merged["plan"])
    cache = (
        pack.picture_cache() if pack is not None else _PictureWriter(out_dir / pack_reuse.FOLDER / pack_reuse.PICTURES)
    )
    try:
        gui_assets.build(
            manifest,
            out_dir / "gui",
            log=gui_log,
            archive=archive if shards is None else shards,
            wide_glyphs=getattr(args, "wide_glyphs", False),
            # The same CHNK reader limit: with dsfcars.asi [archive] gui.sp gets one
            # SPOI per picture too, not shared SPOIs past 177 (research/gui-assets.md).
            root_limit=getattr(args, "root_limit", None) or ENTRY_LIMIT,
            jobs=render_jobs(args.jobs),
            # The disc images by title (logos, names): any file names, FH1 not needed.
            isos=gui_isos(args),
            cache=cache,
            on_pictures_ready=on_pictures_ready,
        )
    except Exception as error:  # noqa: BLE001 - reported; the archive is still usable without pictures
        print(f"gui assets failed: {type(error).__name__}: {error}")
        timings["gui_error"] = f"{type(error).__name__}: {error}"
        emit(progress, "gui_failed", error=timings["gui_error"])
        move_stale_gui(out_dir, timings)
    finally:
        if shards is not None:
            shards.close()
    timings["gui"] = round(time.time() - t, 1)


def move_stale_gui(out_dir: Path, timings: dict) -> None:
    """After a failed GUI step: an earlier run's gui/ (or this run's half) doesn't match the
    new archive's IDs, and install.ps1 installs whatever gui/ holds, so it is moved aside to
    gui-stale-<time>/ (timings["gui_stale"]); nothing is deleted."""
    gui = out_dir / "gui"
    if not gui.exists():
        return
    stale = out_dir / f"gui-stale-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    try:
        gui.rename(stale)
        print(f"moved {gui} to {stale.name}: it doesn't match this archive")
        timings["gui_stale"] = str(stale)
    except OSError as move_error:
        print(f"warning: {gui} doesn't match this archive and could not be moved: {move_error}")


PACKAGES = "packages"  # <build>/packages/<key>.dsfcar (--packages)


def _abort_staged_packages(out_dir: Path, *, drop_existing: bool = True) -> None:
    """Remove staged `packages.new/` and `packages.index.json.new` (and optionally `packages/`)."""
    import shutil

    from dsfforza.build import dsfcar, pack_reuse

    staged = out_dir / (PACKAGES + ".new")
    folder = out_dir / PACKAGES
    pkg_index = out_dir / pack_reuse.FOLDER / dsfcar.PACKAGE_INDEX
    staged_index = pkg_index.with_name(pkg_index.name + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    with contextlib.suppress(OSError):
        staged_index.unlink(missing_ok=True)
    if drop_existing:
        shutil.rmtree(folder, ignore_errors=True)
        with contextlib.suppress(OSError):
            pkg_index.unlink(missing_ok=True)


def _stage_packages(
    args,
    out_dir: Path,
    cars: list[dict],
    progress,
    *,
    builder: str | None = None,
    pack=None,
    image_cache: dict[str, object] | None = None,
    allow_gui_sp: bool = True,
) -> dict:
    """Stage `.dsfcar` packages into `<build>/packages.new` without modifying `<build>/packages`."""
    import shutil

    from dsfforza.build import dsfcar, pack_reuse

    t = time.time()
    folder = out_dir / PACKAGES
    staged = out_dir / (PACKAGES + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    emit(progress, "packages", cars=len(cars))
    pkg_index = out_dir / pack_reuse.FOLDER / dsfcar.PACKAGE_INDEX
    staged_index = pkg_index.with_name(pkg_index.name + ".new")
    reuse_dirs: list[Path] | None = None
    reuse_index_path: Path | None = None
    chunk_digests: dict[str, str] | None = None
    try:
        staged_index.unlink(missing_ok=True)
        if pack is not None and builder_version.reusable(builder):
            reuse_dirs = [folder, *(e.folder / PACKAGES for e in pack.earlier)]
            reuse_index_path = staged_index
            chunk_digests = {
                m: info["sha256"]
                for m, info in pack.chunks.items()
                if isinstance(info, dict) and isinstance(info.get("sha256"), str)
            }
        written = pack_all(
            out_dir,
            [c["media"] for c in cars],
            staged,
            gui_isos(args),
            builder=builder,
            reuse_dirs=reuse_dirs,
            reuse_index_path=reuse_index_path,
            chunk_digests=chunk_digests,
            compression=getattr(args, "car_compression", None),
            image_cache=image_cache,
            jobs=getattr(args, "jobs", None),
            allow_gui_sp=allow_gui_sp,
        )
        return {
            "ok": True,
            "count": len(written),
            "staged": staged,
            "reuse_index_path": reuse_index_path,
            "staged_index": staged_index,
            "pkg_index": pkg_index,
            "seconds": round(time.time() - t, 1),
        }
    except Exception as error:  # noqa: BLE001 - reported; the archive and gui/ are still usable
        return {
            "ok": False,
            "error": error,
            "seconds": round(time.time() - t, 1),
        }


def _commit_staged_packages(out_dir: Path, stage: dict, timings: dict, progress) -> None:
    """Atomically swap `packages.new` into `packages` (or clean up & report error on failure)."""
    import shutil

    folder = out_dir / PACKAGES
    if not stage.get("ok"):
        error = stage["error"]
        _abort_staged_packages(out_dir, drop_existing=True)
        print(f"packages failed: {type(error).__name__}: {error} (no packages for this build)")
        timings["packages_error"] = f"{type(error).__name__}: {error}"
        emit(progress, "packages_failed", error=timings["packages_error"])
        timings["packages_s"] = stage["seconds"]
        return
    try:
        shutil.rmtree(folder, ignore_errors=True)
        stage["staged"].replace(folder)
        if stage["reuse_index_path"] is not None and stage["staged_index"].is_file():
            stage["staged_index"].replace(stage["pkg_index"])
        else:
            with contextlib.suppress(OSError):
                stage["pkg_index"].unlink(missing_ok=True)
        timings["packages"] = stage["count"]
    except Exception as error:  # noqa: BLE001 - reported; the archive and gui/ are still usable
        _abort_staged_packages(out_dir, drop_existing=True)
        print(f"packages failed: {type(error).__name__}: {error} (no packages for this build)")
        timings["packages_error"] = f"{type(error).__name__}: {error}"
        emit(progress, "packages_failed", error=timings["packages_error"])
    timings["packages_s"] = stage["seconds"]


def write_packages(
    args,
    out_dir: Path,
    cars: list[dict],
    timings: dict,
    progress,
    *,
    builder: str | None = None,
    pack=None,
    image_cache: dict[str, object] | None = None,
) -> None:
    """--packages: one .dsfcar per car (src/dsfforza/build/dsfcar.py) in <build>/packages, from
    work/<media>.chnk, the manifest, and the pack step's pictures and images (so after
    pack.save and before --clean-work). They are written to packages.new and swapped in
    whole, so <build>/packages is always one build's complete set. On a failure the build
    stands (as for the GUI step), but the packages go, the earlier ones included (they don't
    match this build), and the report says why (timings packages_error): install.ps1 and
    dsff install refuse such a build (they install only packages)."""
    stage = _stage_packages(args, out_dir, cars, progress, builder=builder, pack=pack, image_cache=image_cache)
    _commit_staged_packages(out_dir, stage, timings, progress)


def pack_all(
    out_dir: Path,
    media: list[str],
    folder: Path,
    isos: list[Path],
    *,
    builder: str | None = None,
    reuse_dirs: list[Path] | None = None,
    reuse_index_path: Path | None = None,
    chunk_digests: dict[str, str] | None = None,
    compression: str | None = None,
    image_cache: dict[str, object] | None = None,
    jobs: int | None = None,
    allow_gui_sp: bool = True,
) -> list[Path]:
    """dsfcar.pack for every car, or ValueError when a car got no package."""
    from dsfforza.build import dsfcar

    kwargs = {}
    if reuse_dirs is not None:
        kwargs["reuse_dirs"] = reuse_dirs
    if reuse_index_path is not None:
        kwargs["reuse_index_path"] = reuse_index_path
    if chunk_digests is not None:
        kwargs["chunk_digests"] = chunk_digests
    if compression is not None:
        kwargs["compression"] = compression
    if image_cache is not None:
        kwargs["image_cache"] = image_cache
    if jobs is not None:
        kwargs["jobs"] = jobs
    if not allow_gui_sp:
        kwargs["allow_gui_sp"] = False
    written = dsfcar.pack(out_dir, media, folder, isos=isos, builder=builder, **kwargs)
    if len(written) != len(media):
        raise ValueError(f"{len(written)} packages for {len(media)} cars")
    return written


def gui_isos(args) -> list[Path]:
    """The disc images the GUI step and the packages read: --iso, else assets/*.iso (none in cache-only mode)."""
    if getattr(args, "cache_only", False):
        return []
    return [Path(i) for i in (getattr(args, "iso", None) or forza_roster.default_images())]


def pack_outputs(out_dir: Path, cars: list[dict], *, gui: bool) -> list[str]:
    """The files a pack of `cars` wrote, relative to out_dir (dngvehicles.json and .lua are
    written every time): the archive, or its merge plan when it wasn't written, gui/ (not
    the previews of cars no longer in it) and pack/pictures/."""
    from dsfforza.build import pack_reuse

    names = {f"dsfforza_{c['media'].lower()}" for c in cars}
    out = [ARCHIVE, "dngvehicles.json", MERGE_PLAN]
    folder = out_dir / "gui"
    if gui and folder.is_dir():
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            if path.parent == folder and path.name.startswith("dsfforza_") and path.stem not in names:
                continue
            out.append(path.relative_to(out_dir).as_posix())
    pictures = out_dir / pack_reuse.FOLDER / pack_reuse.PICTURES
    out += [
        f"{pack_reuse.FOLDER}/{pack_reuse.PICTURES}/{n}.dds" for n in sorted(names) if (pictures / f"{n}.dds").is_file()
    ]
    return out


def write_report(
    out_dir: Path,
    archive: Path,
    cars: list[dict],
    failed: list[dict],
    timings: dict,
    started: float,
    args,
    results: dict | None = None,
) -> None:
    """batch-report.json (per car its host, lint, fallback, time, LODs, sizes and engine
    sound; the failures by cause; the reuse record) and the summary printed at the end of
    a build."""
    from dsfforza.convert import engine_sound

    timings["total"] = round(time.time() - started, 1)
    causes: dict[str, list[str]] = {}
    for f in failed:
        causes.setdefault(f.get("cause") or "?", []).append(f["media"])
    sounds = {c["media"]: engine_sound.summary(c.get("forza_sound") or {}) for c in cars}
    report = {
        "archive": str(archive),
        "archive_bytes": archive.stat().st_size if archive.exists() else None,
        "jobs": args.jobs,
        "timings_s": timings,
        "ok": [
            {
                "spool_id": c["spool_id"],
                "media": c["media"],
                "game": c["game"],
                "host": c["host"],
                "host_name": c["host_name"],
                "lint": c.get("lint"),
                "fallback": c.get("batch_fallback"),
                "seconds": (results or {}).get(c["media"], {}).get("seconds"),
                "lods": c.get("lods"),
                "sizes": c.get("sizes"),
                "sound": sounds[c["media"]],
            }
            for c in cars
        ],
        "failed": [{k: f.get(k) for k in ("media", "spool_id", "cause", "error")} for f in failed],
        "failed_by_cause": causes,
        "forza_sound": {
            "cars": sum(s["forza"] for s in sounds.values()),
            "host_sound": {m: s["reason"] for m, s in sounds.items() if not s["forza"]},
            "previews": str(out_dir / "sound"),
        },
        "fallbacks": {
            c["media"]: {
                "fallback": c.get("batch_fallback"),
                "first_cause": (results or {}).get(c["media"], {}).get("first_cause"),
            }
            for c in cars
            if c.get("batch_fallback")
        },
    }
    if getattr(args, "reuse_record", None):
        report["reuse"] = args.reuse_record
    (out_dir / "batch-report.json").write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    print(
        f"\n{len(cars)} cars built, {len(failed)} failed; total {timings['total']:.0f} s "
        f"({', '.join(f'{k} {v}' for k, v in timings.items() if k != 'total')})"
    )
    for cause, names in sorted(causes.items()):
        print(f"  {cause}: {', '.join(names)}")
    for media, f in report["fallbacks"].items():
        print(f"  built {f['fallback']}: {media} (first try: {f['first_cause']})")
    if cars:
        print(f"  Forza engine sound: {report['forza_sound']['cars']} of {len(cars)} cars")
        for media, reason in report["forza_sound"]["host_sound"].items():
            print(f"  host sound: {media} ({reason})")
    if archive.exists():
        print(f"archive {archive} ({archive.stat().st_size / 2**20:.0f} MiB), report {out_dir / 'batch-report.json'}")
