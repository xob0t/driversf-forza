"""Pyodide Web Worker Python engine for the static browser Web Builder (`web/`).

Importable and unit-testable under both CPython and Pyodide (Emscripten wasm32):

- `discover(game_dir, forza_files, cache_dir)` — extracts `vehiclestats.lua` and Forza
  `gamedb.slt`, scans discs and FM4 DLC STFS packs via `forza_roster`, reads installed
  `car_manager` state (read-only, including legacy format-1 states), and returns a
  JSON-serializable roster with install/update status.
- `prewarm(game_dir, forza_files, cache_dir)` — builds shared caches once
  (`host-survey.json`, `dsf-fleet.json`, `vanilla-banks.json`, `glass-donors`,
  `backdrop-v3`) before fanning out worker slots.
- `build_car(job_dict)` — converts one car (`port_batch.worker` with automatic fallback
  retries), renders its garage picture + badge/plate/emblem, packs and validates a
  `.dsfcar` package, and returns the raw `.dsfcar` and preview PNG bytes.
- `apply_manager(game_dir, actions, packages_dir)` — runs `car_manager.Manager` to
  install packages, apply enable/disable/remove actions, and regenerate
  `dsfcars/generated/` (into an optional writable staging dir when `game_dir` is
  mounted read-only via WORKERFS).
"""

from __future__ import annotations

import contextlib
import dataclasses
import gc
import io
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
import traceback
import types
import zipfile
from pathlib import Path
from typing import Any

# Ensure `/repo/src` is on `sys.path` inside Pyodide (no-op if already installed in CPython).
_REPO_SRC = Path("/repo/src")
if _REPO_SRC.is_dir() and str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))


class _NoOpThreadpoolLimits:
    """Pure-Python no-op stand-in for `threadpoolctl.threadpool_limits` in single-threaded WASM."""

    def __init__(self, limits: Any = None, user_api: Any = None) -> None:
        self.limits = limits
        self.user_api = user_api

    def __enter__(self) -> _NoOpThreadpoolLimits:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def restore_original_limits(self) -> None:
        return None

    def unregister(self) -> None:
        return None


class _NoOpThreadpoolController:
    """Pure-Python no-op stand-in for `threadpoolctl.ThreadpoolController`."""

    def info(self) -> list[dict[str, Any]]:
        return []

    def limit(self, *, limits: Any = None, user_api: Any = None) -> _NoOpThreadpoolLimits:
        return _NoOpThreadpoolLimits(limits=limits, user_api=user_api)


def install_threadpoolctl_stub(*, force: bool = False) -> bool:
    """Register a no-op `threadpoolctl` module in `sys.modules` (single-threaded WASM needs no BLAS limiter)."""
    if not force and "threadpoolctl" in sys.modules:
        return False
    if not force:
        try:
            import threadpoolctl  # noqa: F401
        except ImportError:
            pass
        else:
            return False
    mod = types.ModuleType("threadpoolctl")
    mod.threadpool_limits = _NoOpThreadpoolLimits  # type: ignore[attr-defined]
    mod.threadpool_info = list  # type: ignore[attr-defined]
    mod.ThreadpoolController = _NoOpThreadpoolController  # type: ignore[attr-defined]
    sys.modules["threadpoolctl"] = mod
    return True


if sys.platform == "emscripten":
    install_threadpoolctl_stub()


# --- WASM / Pyodide bridges -----------------------------------------------------------------


def _proxy_to_bytes(obj: Any) -> bytes:
    """Copy a Pyodide JsProxy (Uint8Array) or Python buffer into `bytes`."""
    if hasattr(obj, "to_bytes"):
        data = obj.to_bytes()
        if hasattr(obj, "destroy"):
            obj.destroy()
        return data
    return bytes(obj)


def _bytes_to_js(data: bytes) -> Any:
    """Pass `bytes` cleanly to JS (as a Uint8Array in Pyodide, unchanged in CPython)."""
    try:
        from pyodide.ffi import to_js  # type: ignore[import-not-found]
    except ImportError:
        return data
    return to_js(data)


def _find_xma_bridge() -> Any:
    """Find a JS/WASM FSB4 decoder registered as `dsff_xma` or `globalThis.dsffXmaDecoder`."""
    try:
        import dsff_xma  # type: ignore[import-not-found]
    except ImportError:
        pass
    else:
        return dsff_xma
    try:
        import js  # type: ignore[import-not-found]
    except ImportError:
        return None
    else:
        return getattr(js, "dsffXmaDecoder", None)


def install_xma_decoder(bridge: Any = None) -> bool:
    """Register the JS/WASM FSB4 XMA decoder with `forza_audio` when available."""
    bridge = bridge if bridge is not None else _find_xma_bridge()
    if bridge is None:
        return False

    decode_bank_js = getattr(bridge, "decodeFsbBank", None)
    decode_subsong_js = getattr(bridge, "decodeFsbSubsong", None)
    if decode_bank_js is None and decode_subsong_js is None:
        return False

    from dsfforza.formats import forza_audio as fa

    def _decode_bank(fsb_path: Path, fsb: fa.Fsb, out_dir: Path) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        fsb_arg = _bytes_to_js(fsb_path.read_bytes())
        written: list[Path] = []
        if decode_bank_js is not None:
            entries = decode_bank_js(fsb_arg)
            by_index = {s.index: s for s in fsb.subsongs}
            try:
                for entry in entries:
                    idx = int(entry.index if hasattr(entry, "index") else entry["index"])
                    sub = by_index[idx]
                    wav_obj = entry.wavBytes if hasattr(entry, "wavBytes") else entry["wavBytes"]
                    target = (out_dir / f"{sub.index:02d}_{fa.safe(sub.name)}.wav").resolve()
                    target.write_bytes(_proxy_to_bytes(wav_obj))
                    written.append(target)
            finally:
                if hasattr(entries, "destroy"):
                    entries.destroy()
            written.sort()
        else:
            for sub in fsb.subsongs:
                wav_obj = decode_subsong_js(fsb_arg, sub.index)
                target = (out_dir / f"{sub.index:02d}_{fa.safe(sub.name)}.wav").resolve()
                target.write_bytes(_proxy_to_bytes(wav_obj))
                written.append(target)
        return written

    fa.set_bank_decoder(_decode_bank)
    return True


def _disable_host_priority() -> None:
    """No-op OS process priority helpers when running inside Emscripten Web Workers."""
    from dsfforza.build import gentle, port_batch

    port_batch.lower_priority = lambda: None
    gentle.set_idle = lambda: None
    gentle.apply = lambda: None


def configure_runtime(game_dir: str | Path, cache_dir: str | Path | None = None) -> dict[str, Any]:
    """Configure environment variables and runtime bridges for worker execution."""
    os.environ["DSF_GAME_DIR"] = str(Path(game_dir))
    os.environ["DSFFORZA_POOL"] = "off"
    os.environ["DSFFORZA_STORE"] = "off"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    if cache_dir is not None:
        glass_dir = str(Path(cache_dir) / "glass-donors")
        os.environ["DSFF_GLASS_DONOR_CACHE"] = glass_dir
        os.environ["DSFFORZA_GLASS_DONOR_CACHE"] = glass_dir
        os.environ["DSFF_DAMAGE_CACHE"] = str(Path(cache_dir) / "damage-host")
    if sys.platform == "emscripten":
        install_threadpoolctl_stub()
        _disable_host_priority()

    xma_ok = install_xma_decoder()
    from dsfforza import _accel

    accel_st = _accel.status()
    return {"xma_wasm": xma_ok, "accel": accel_st.state, "accel_detail": accel_st.detail}


@contextlib.contextmanager
def _with_out_paths(cache_dir: str | Path):
    """Ensure cache/derived-data module globals point under `cache_dir` (hermetic in tests)."""
    from dsfforza import REPO
    from dsfforza.build import handling_dsf, host_select
    from dsfforza.convert import engine_sound
    from dsfforza.game import gui_assets

    cache = Path(cache_dir)
    out_root = cache.parent if cache.name == "cache" else cache
    if cache.resolve() == (REPO / "out" / "cache").resolve():
        yield out_root, cache
        return

    lua_a = out_root / "lua-src" / "LuaScripts" / "vehiclestats" / "vehiclestats.lua"
    lua_b = out_root / "lua-src" / "LuaScripts.copy" / "vehiclestats" / "vehiclestats.lua"
    orig_survey = host_select.survey
    saved = (
        host_select.DEFAULT_LUA,
        host_select.SURVEY_CACHE,
        host_select.DOORS_MEMO,
        orig_survey,
        handling_dsf.FLEET_CACHE,
        engine_sound.CACHE,
        gui_assets.CACHE,
        gui_assets.VEHICLE_STATS_LUA,
    )
    host_select.DEFAULT_LUA = lua_a
    host_select.SURVEY_CACHE = cache / "host-survey.json"
    host_select.DOORS_MEMO = cache / "carbin-doors.json"
    handling_dsf.FLEET_CACHE = cache / "dsf-fleet.json"
    engine_sound.CACHE = cache / "sound"
    gui_assets.CACHE = cache / "gui"
    gui_assets.VEHICLE_STATS_LUA = lua_b

    # host_select.survey binds DEFAULT_LUA/SURVEY_CACHE as default-argument values at import time,
    # so re-bind omitted defaults dynamically to the patched paths (avoids recomputing host_survey
    # inside handling_dsf.load_fleet during prewarm).
    def _patched_survey(dsf=None, lua=None, cache=None, *args, **kwargs):
        return orig_survey(
            dsf,
            host_select.DEFAULT_LUA if lua is None else lua,
            host_select.SURVEY_CACHE if cache is None else cache,
            *args,
            **kwargs,
        )

    host_select.survey = _patched_survey
    try:
        yield out_root, cache
    finally:
        (
            host_select.DEFAULT_LUA,
            host_select.SURVEY_CACHE,
            host_select.DOORS_MEMO,
            host_select.survey,
            handling_dsf.FLEET_CACHE,
            engine_sound.CACHE,
            gui_assets.CACHE,
            gui_assets.VEHICLE_STATS_LUA,
        ) = saved


@contextlib.contextmanager
def _with_dlc_packages(packages: list[Any]):
    """Bind `fm4_dlc.packages()` to explicit user-selected DLC packages when provided."""
    from dsfforza.build import fm4_dlc, forza_roster

    unique = forza_roster.unique_packages(packages)
    if not unique:
        yield
        return
    orig = fm4_dlc.packages

    def _override(root: Path | None = None):
        if root is None:
            return list(unique)
        return orig(root)

    fm4_dlc.packages = _override
    try:
        yield
    finally:
        fm4_dlc.packages = orig


CAR_TEXTS_CACHE_FILE = "car-texts.json"
FH4_ROSTER_CACHE_FILE = "fh4-roster.json"
_SQLITE_MAGIC = b"SQLite format 3\x00"


def _path_stamp(path: Path) -> tuple[str, int, int] | None:
    """Cache stamp `(path, size, mtime_ns)` for a file, or None when absent."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_size, st.st_mtime_ns)


def _ui_cache_key(isos: list[Path]) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Deterministic stamp key for `(isos, fm4_dlc.packages())`."""
    from dsfforza.build import fm4_dlc

    pkgs = fm4_dlc.packages()
    return (
        tuple(_path_stamp(p) for p in isos),
        tuple(_path_stamp(Path(getattr(p, "path", p))) for p in pkgs),
    )


def _ui_key_to_json(ui_key: tuple[tuple[Any, ...], tuple[Any, ...]]) -> list[list[list[Any] | None]]:
    return [[list(item) if item is not None else None for item in group] for group in ui_key]


def _save_car_texts_cache(
    cache_dir: Path,
    ui_key: tuple[tuple[Any, ...], tuple[Any, ...]],
    texts_map: dict[tuple[str, str], dict[str, Any]],
) -> None:
    """Persist resolved `car_texts` in `cache_dir/car-texts.json` so build workers skip reopening SQLite/.str."""
    from dsfforza.build import _fs

    payload = {
        "version": 1,
        "ui_key": _ui_key_to_json(ui_key),
        "texts": {f"{game}\0{media}": val for (game, media), val in texts_map.items()},
    }
    target = Path(cache_dir) / CAR_TEXTS_CACHE_FILE
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        _fs.write_atomic(target, json.dumps(payload, ensure_ascii=False).encode("utf-8"), keep_if_locked=True)


def _load_car_texts_cache(
    cache_dir: Path | None,
    ui_key: tuple[tuple[Any, ...], tuple[Any, ...]],
) -> dict[tuple[str, str], dict[str, Any]] | None:
    """Load `cache_dir/car-texts.json` when its `ui_key` matches the currently mounted Forza sources."""
    if cache_dir is None:
        return None
    target = Path(cache_dir) / CAR_TEXTS_CACHE_FILE
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("ui_key") != _ui_key_to_json(ui_key):
        return None
    entries = raw.get("texts")
    if not isinstance(entries, dict):
        return None
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for k, val in entries.items():
        if isinstance(k, str) and "\0" in k and isinstance(val, dict):
            game, media = k.split("\0", 1)
            out[(game, media)] = val
    return out


class _RenderAssetsCache:
    """Worker-local cache for car-invariant GUI assets used by `_render_car_images`.

    Every entry is keyed by the source files' `(path, size, mtime_ns)` stamps so changes to
    mounted game files or Forza ISOs invalidate automatically. Calling `clear()` (e.g. from
    `discover()`) closes open ISO/ZIP handles and releases all cached buffers.
    """

    def __init__(self) -> None:
        self.template_key: Any = None
        self.template: bytes | None = None
        self.ui_key: Any = None
        self.ui: Any = None
        self.logos: dict[str, Any] = {}
        self.emblems: dict[tuple[Any, Any, str], bytes] = {}
        self.backdrop_key: Any = None
        self.backdrop: Any = None
        self.codes_key: Any = None
        self.codes: tuple[dict[str, Any], dict[Any, Any]] | None = None
        self.fonts_key: Any = None
        self.fonts: tuple[Any, dict[Any, Any]] | None = None
        self.texts_key: Any = None
        self.texts: dict[tuple[str, str], dict[str, Any]] = {}
        self.fh4_emblem_key: Any = None
        self.fh4_emblem: bytes | None = None
        self.fh4_face_key: Any = None
        self.fh4_face: Any = None

    def clear(self) -> None:
        if self.ui is not None:
            with contextlib.suppress(Exception):  # noqa: BLE001
                self.ui.close()
        self.template_key = None
        self.template = None
        self.ui_key = None
        self.ui = None
        self.logos.clear()
        self.emblems.clear()
        self.backdrop_key = None
        self.backdrop = None
        self.codes_key = None
        self.codes = None
        self.fonts_key = None
        self.fonts = None
        self.texts_key = None
        self.texts.clear()
        self.fh4_emblem_key = None
        self.fh4_emblem = None
        self.fh4_face_key = None
        self.fh4_face = None

    def get_template(self, gui_sp: Path) -> bytes | None:
        from dsfforza.formats import chnk
        from dsfforza.game import gui_assets

        key = _path_stamp(gui_sp)
        if key is None:
            self.template_key = None
            self.template = None
            return None
        if self.template_key != key:
            with gui_sp.open("rb") as stream:
                root = chnk.read_chunk(stream, 0, depth=0)
                ssic_idx = next((i for i, e in enumerate(root.entries) if e.tag == "SSIC"), None)
                if ssic_idx is None:
                    self.template = None
                else:
                    root.entries[ssic_idx] = chnk.parse_entry(stream, root.entries[ssic_idx], depth=2)
                    tables = gui_assets.read_tables(stream, root)
                    uid = tables["names"].get(gui_assets.name_hash("nissan_370z"))
                    if uid is None:
                        self.template = None
                    else:
                        index = tables["order"].index(uid)
                        root_index = next(r[1] for r in tables["records"] if r[0] == index)
                        root.entries[root_index] = chnk.parse_entry(stream, root.entries[root_index])
                        self.template = gui_assets.find_picture(stream, root, "nissan_370z")
            self.template_key = key
        return self.template

    def get_ui(self, isos: list[Path]) -> tuple[Any, Any]:
        from dsfforza.game import gui_assets

        key = _ui_cache_key(isos)
        if self.ui is None or self.ui_key != key:
            if self.ui is not None:
                with contextlib.suppress(Exception):  # noqa: BLE001
                    self.ui.close()
            self.ui = gui_assets.ForzaUI.of(isos)
            self.ui_key = key
            self.logos.clear()
            self.emblems.clear()
        return self.ui, key

    def get_logo(self, ui: Any, name: str) -> Any:
        from dsfforza.game import gui_assets

        if name not in self.logos:
            self.logos[name] = gui_assets.logo_image(ui, name)
        return self.logos[name]

    def get_emblem(self, ui: Any, ui_key: Any, template: bytes | None, gui_key: Any, game: str | None = None) -> bytes:
        from dsfforza.game import gui_assets

        game_key = (game or "").upper()
        key = (ui_key, gui_key, game_key)
        cached = self.emblems.get(key)
        if cached is None:
            cached, _ = gui_assets.emblem_dds(ui, template, game=game_key or None)
            self.emblems[key] = cached
        return cached

    def get_backdrop(self, gui_sp: Path, dsf: Path, fonts_path: Path) -> Any:
        from dsfforza.game import gui_assets

        key = (
            _path_stamp(gui_sp),
            _path_stamp(dsf),
            _path_stamp(fonts_path),
            _path_stamp(gui_assets.VEHICLE_STATS_LUA),
            str(gui_assets.CACHE),
        )
        if self.backdrop is None or self.backdrop_key != key:
            self.backdrop = gui_assets.vanilla_backdrop(gui_sp, jobs=1)
            self.backdrop_key = key
        return self.backdrop

    def get_vanilla_codes(
        self, locale_eng: Path
    ) -> tuple[dict[str, Any], dict[Any, Any], dict[tuple[str, str], tuple[int, str]]]:
        from dsfforza.game import gui_assets

        key = (_path_stamp(locale_eng), _path_stamp(gui_assets.VEHICLE_STATS_LUA))
        if self.codes is None or self.codes_key != key:
            strings = gui_assets.read_strings(locale_eng) if locale_eng.is_file() else {}
            makes, models = gui_assets.vanilla_codes(strings)
            self.codes = (makes, models, gui_assets.normalized_models(models))
            self.codes_key = key
        return self.codes

    def get_fonts(self, fonts_path: Path) -> tuple[Any, dict[Any, Any]]:
        from dsfforza.game import gui_assets

        key = _path_stamp(fonts_path)
        if self.fonts is None or self.fonts_key != key:
            self.fonts = gui_assets.glyph_images(fonts_path)
            self.fonts_key = key
        return self.fonts

    def seed_car_texts(
        self,
        entries: list[dict[str, Any]],
        texts: dict[str, dict[str, Any]],
        ui_key: Any,
        cache_dir: Path | None = None,
    ) -> None:
        if self.texts_key != ui_key:
            self.texts.clear()
            self.texts_key = ui_key
        for entry in entries:
            media = str(entry["media"])
            info = texts.get(media)
            if isinstance(info, dict):
                self.texts[(str(entry.get("game", "")).upper(), media)] = dict(info)
        if cache_dir is not None and self.texts:
            _save_car_texts_cache(cache_dir, ui_key, self.texts)

    def get_car_text(
        self,
        entry: dict[str, Any],
        isos: list[Path],
        ui_key: Any,
        *,
        cache_dir: Path | None = None,
    ) -> dict[str, Any]:
        from dsfforza.game import gui_assets

        if self.texts_key != ui_key:
            self.texts.clear()
            self.texts_key = ui_key
            loaded = _load_car_texts_cache(cache_dir, ui_key)
            if loaded:
                self.texts.update(loaded)
        tkey = (str(entry.get("game", "")).upper(), str(entry["media"]))
        if tkey not in self.texts:
            self.texts[tkey] = gui_assets.car_texts([entry], isos)[entry["media"]]
        return self.texts[tkey]

    def get_fh4_emblem(self, cars: Path, template: bytes | None, gui_key: Any) -> bytes:
        from PIL import Image

        from dsfforza.build import fh4 as fh4_build
        from dsfforza.game import gui_assets

        key = (os.path.normcase(str(cars)), gui_key)
        if self.fh4_emblem is None or self.fh4_emblem_key != key:
            with fh4_build._emblem_source(cars) as (archive, name):
                ns = fh4_build.reader()
                ns["open"] = lambda k, *_args: io.BytesIO(archive.read(k))
                texture = ns["Texture"](name)
                texture.deserialize()
            image = Image.open(io.BytesIO(texture.buffer)).convert("RGBA")
            logo = gui_assets.Image(*image.size, image.tobytes())
            self.fh4_emblem = gui_assets.picture_dds(gui_assets.forza_emblem_tile(logo), template)
            self.fh4_emblem_key = key
        return self.fh4_emblem

    def get_fh4_plate_face(self, fonts_zip: Path) -> Any:
        from dsfforza.game import plate_fonts

        if not fonts_zip.is_file():
            return None
        key = _path_stamp(fonts_zip)
        if self.fh4_face_key != key:
            self.fh4_face = plate_fonts.fh4_face(fonts_zip)
            self.fh4_face_key = key
        return self.fh4_face


_RENDER_CACHE = _RenderAssetsCache()
_CLASSIFY_CACHE: dict[Any, tuple[list[Path], list[Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]] = {}
_DISCOVER_CACHE_STATE: dict[str, Any] = {"input_key": None}
_BACKDROP_STATE: dict[str, Any] = {}
_BACKDROP_CHUNK_REF: dict[str, Any] = {}
_VERIFIED_CAR_SP_SUMMARIES: dict[str, Any] = {}
_VERIFIED_SUMMARY_MAX = 64


def clear_caches() -> None:
    """Release all worker-local in-memory caches and open ISO handles."""
    _EMBLEM_CACHE.clear()
    _RENDER_CACHE.clear()
    _CLASSIFY_CACHE.clear()
    _BACKDROP_STATE.clear()
    _BACKDROP_CHUNK_REF.clear()
    _VERIFIED_CAR_SP_SUMMARIES.clear()
    _BUILDER_VERSION_CACHE["key"] = None
    _BUILDER_VERSION_CACHE["value"] = None
    _DISCOVER_CACHE_STATE["input_key"] = None


# --- Forza source classification & game data ------------------------------------------------


def _is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC
    except OSError:
        return False


def _is_fh4_encrypted_db(path: Path) -> bool:
    from dsfforza.formats import fh4_gamedb_crypto

    return fh4_gamedb_crypto.is_encrypted_fh4_gamedb(path)


def _fh4_db_kind(path: Path) -> str | None:
    """Return `'full'`, `'metadata'`, `'encrypted'`, or None for `path`."""
    from dsfforza.formats import fh4_db

    if not _is_sqlite_file(path):
        return "encrypted" if _is_fh4_encrypted_db(path) else None
    try:
        with fh4_db.connect(path) as db:
            if fh4_db.has_powertrain(db):
                return "full"
            cols = fh4_db._columns(db, "Data_Car")
            if {"isopenwheel", "visibleonlyifowned"} <= cols:
                return "metadata"
            return None
    except (OSError, ValueError, Exception):  # noqa: BLE001 - sqlite3.Error / bad schema
        return None


def _is_fh4_reader_file(path: Path) -> bool:
    import hashlib

    from dsfforza.convert.fh4 import scene as fh4_scene

    if path.name.lower() != "carbin_importer.py" or not path.is_file():
        return False
    try:
        digest = hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    except (OSError, UnicodeDecodeError):
        return False
    return digest == fh4_scene.READER


def _is_fh4_cars_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(p.suffix.lower() == ".zip" and p.stem.casefold() != "shared" for p in path.iterdir())


def classify_fh4_sources(
    forza_files: list[str | Path],
) -> tuple[Path | None, Path | None, Path | None, dict[str, Any] | None, list[str]]:
    """Locate FH4 `media/cars` directory, decrypted SQLite export, and optional pinned reader."""
    fh4_cars: Path | None = None
    fh4_db_path: Path | None = None
    fh4_db_kind: str | None = None
    fh4_reader: Path | None = None
    notes: list[str] = []

    for raw in forza_files:
        path = Path(raw)
        if path.is_dir():
            if _is_fh4_cars_dir(path):
                fh4_cars = fh4_cars or path
            elif _is_fh4_cars_dir(path / "media" / "cars"):
                fh4_cars = fh4_cars or (path / "media" / "cars")
            elif _is_fh4_cars_dir(path / "cars"):
                fh4_cars = fh4_cars or (path / "cars")
            continue
        if not path.is_file():
            continue
        if _is_fh4_reader_file(path):
            fh4_reader = path
            continue
        db_kind = _fh4_db_kind(path)
        if db_kind is not None and (fh4_db_path is None or (db_kind == "full" and fh4_db_kind != "full")):
            fh4_db_path = path
            fh4_db_kind = db_kind

    if fh4_db_path is None and fh4_cars is not None:
        bundled_db = fh4_cars.parent / "stripped" / "gamedbRC.slt"
        if bundled_db.is_file() and _is_fh4_encrypted_db(bundled_db):
            fh4_db_path = bundled_db
            fh4_db_kind = "encrypted"

    if fh4_reader is not None:
        os.environ["DSFF_FH4_READER"] = str(fh4_reader)
    elif os.environ.get("DSFF_FH4_READER") and not Path(os.environ["DSFF_FH4_READER"]).is_file():
        os.environ.pop("DSFF_FH4_READER", None)

    if fh4_cars is None and fh4_db_path is None:
        return None, None, fh4_reader, None, notes

    archive_count = (
        sum(1 for p in fh4_cars.glob("*.zip") if p.stem.casefold() != "shared") if fh4_cars is not None else 0
    )
    info = {
        "cars": str(fh4_cars) if fh4_cars is not None else None,
        "db": str(fh4_db_path) if fh4_db_path is not None else None,
        "db_kind": fh4_db_kind,
        "archives": archive_count,
        "reader": str(fh4_reader) if fh4_reader is not None else None,
    }
    return fh4_cars, fh4_db_path, fh4_reader, info, notes


def classify_forza_files(
    forza_files: list[str | Path],
) -> tuple[list[Path], list[Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Classify mounted Forza files into disc ISOs and STFS DLC packages by content."""
    from dsfforza.build import forza_roster

    cache_key = tuple((os.path.normcase(str(Path(raw))), _path_stamp(Path(raw))) for raw in forza_files)
    cached = _CLASSIFY_CACHE.get(cache_key)
    if cached is not None:
        isos, packages, discs_info, packs_info, notes = cached
        return list(isos), list(packages), [dict(d) for d in discs_info], [dict(p) for p in packs_info], list(notes)

    isos: list[Path] = []
    packages: list[Any] = []
    discs: list[Any] = []
    discs_info: list[dict[str, Any]] = []
    packs_info: list[dict[str, Any]] = []
    notes: list[str] = []
    seen_paths: set[str] = set()

    for raw in forza_files:
        path = Path(raw)
        key = os.path.normcase(str(path.resolve()))
        if key in seen_paths:
            continue
        seen_paths.add(key)
        if path.is_dir():
            continue
        if not path.is_file():
            notes.append(f"{path.name}: file not found; skipped")
            continue
        if path.name.lower() == "carbin_importer.py" or _is_sqlite_file(path) or _is_fh4_encrypted_db(path):
            continue

        # Check STFS header first (4 bytes) so DLC packs are never mis-probed as XISO.
        pkg = forza_roster.identify_package(path)
        if pkg is not None:
            packages.append(pkg)
            packs_info.append(
                {
                    "path": str(path),
                    "file": path.name,
                    "game": pkg.game,
                    "name": pkg.name or path.name,
                    "where": pkg.where,
                    "valid": pkg.game is not None,
                    "error": pkg.error,
                }
            )
            continue

        disc = forza_roster.identify(path)
        if disc.game is not None:
            isos.append(path)
            discs.append(disc)
            discs_info.append(
                {
                    "path": str(path),
                    "file": path.name,
                    "game": disc.game,
                    "disc": disc.disc,
                    "discs": disc.discs,
                    "where": disc.where,
                }
            )
        else:
            notes.append(f"{path.name}: {disc.where}; skipped")

    _, disc_notes = forza_roster.disc_summary(discs) if discs else ([], [])
    _, pack_notes = forza_roster.package_summary(packages) if packages else ([], [])
    notes.extend(disc_notes)
    notes.extend(pack_notes)
    if len(_CLASSIFY_CACHE) >= 8:
        _CLASSIFY_CACHE.clear()
    _CLASSIFY_CACHE[cache_key] = (list(isos), list(packages), list(discs_info), list(packs_info), list(notes))
    return isos, packages, discs_info, packs_info, notes


def _prepare_game_data(
    game_dir: Path,
    isos: list[Path],
    out_root: Path,
    cache_dir: Path,
    notes: list[str],
    *,
    force: bool = False,
) -> dict[str, str]:
    """Extract `vehiclestats.lua` and `gamedb.slt` under `out_root` / `cache_dir`."""
    from dsfforza import REPO
    from dsfforza.build import _fs, port_car
    from dsfforza.game import game_data

    done: dict[str, str] = {}
    if out_root.resolve() == (REPO / "out").resolve() and (game_dir / "media" / "ScriptsLuaScripts.fchunk").is_file():
        prepared = game_data.prepare(game_dir, isos, log=notes.append, force=force)
        return {k: str(v) for k, v in prepared.items()}

    package = game_dir / "media" / "ScriptsLuaScripts.fchunk"
    if package.is_file():
        text: str | None = None
        for variant in ("LuaScripts", "LuaScripts.copy"):
            target = out_root / "lua-src" / variant / "vehiclestats" / "vehiclestats.lua"
            if target.exists() and not force:
                done[f"vehiclestats ({variant})"] = str(target)
                continue
            text = text or game_data.vehiclestats_text(package)
            target.parent.mkdir(parents=True, exist_ok=True)
            _fs.write_atomic(target, text.replace("\n", "\r\n").encode("utf-8"), keep_if_locked=True)
            done[f"vehiclestats ({variant})"] = str(target)
    else:
        notes.append(f"missing {package.name}; vanilla vehicleStats not extracted")

    for name in ("FH1", "FM4"):
        cached = port_car.extract_gamedb(isos, name, cache_dir)
        if cached is None:
            continue
        db = out_root / "db" / f"{name.lower()}_gamedb.slt"
        if force or not db.exists() or db.stat().st_size != cached.stat().st_size:
            db.parent.mkdir(parents=True, exist_ok=True)
            _fs.write_atomic(db, cached.read_bytes(), keep_if_locked=True)
        done[f"gamedb {name}"] = str(db)
    return done


# --- Read-only installed manager state ------------------------------------------------------


def _read_car_manifest(cars_dir: Path, key: str, raw_entry: dict[str, Any]) -> dict[str, Any] | None:
    """Read `car.json` for an installed car, falling back to format-1 inline manifest."""
    from dsfforza.build import dsfcar

    manifest_path = cars_dir / key / dsfcar.MANIFEST
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    inline = raw_entry.get("manifest")
    return inline if isinstance(inline, dict) else None


def read_installed_state(game_dir: str | Path) -> tuple[dict[str, Any], list[str], list[str]]:
    """Read `dsfcars/cars/manager.json` read-only without mutating `game_dir`.

    Supports missing `manager.json`, format-1 (embedded manifests), and format-2 states.
    Returns `(status_data, legacy_layout, warnings)`.
    """
    from dsfforza.build import car_manager, dsfcar

    game = Path(game_dir)
    legacy = [str(p).replace("\\", "/") for p in car_manager.old_layout(game)]
    warnings: list[str] = []
    empty: dict[str, Any] = {"cars": [], "removed": []}

    cars_dir = game / car_manager.CARS_DIR
    state_path = cars_dir / car_manager.STATE
    if not state_path.is_file():
        return empty, legacy, warnings

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        warnings.append(f"could not read {state_path.name}: {error}")
        return empty, legacy, warnings

    if not isinstance(state, dict):
        warnings.append(f"{state_path.name} is not a JSON object")
        return empty, legacy, warnings

    fmt = state.get("format")
    if fmt not in (1, car_manager.STATE_FORMAT):
        warnings.append(f"{state_path.name}: unsupported state format {fmt!r}")
        return empty, legacy, warnings

    raw_cars = state.get("cars") if isinstance(state.get("cars"), dict) else {}
    raw_ids = state.get("ids") if isinstance(state.get("ids"), dict) else {}

    cars_out: list[dict[str, Any]] = []
    for key, car in sorted(raw_cars.items(), key=lambda kv: int(kv[1].get("id", 0)) if isinstance(kv[1], dict) else 0):
        if not isinstance(car, dict):
            continue
        manifest = _read_car_manifest(cars_dir, key, car)
        src = (manifest or {}).get("source")
        src = src if isinstance(src, dict) else {}
        names = (manifest or {}).get("names")
        names = names if isinstance(names, dict) else {}
        cars_out.append(
            {
                "key": key,
                "id": car.get("id"),
                "version": car.get("version"),
                "enabled": bool(car.get("enabled", True)),
                "sha256": car.get("sha256"),
                "display": names.get("display"),
                "make": names.get("make"),
                "model": names.get("model"),
                "year": names.get("year"),
                "builder": dsfcar.builder_of(manifest),
                "game": src.get("game"),
                "media": src.get("media"),
            }
        )

    removed = [{"key": k, "id": raw_ids[k]} for k in sorted(set(raw_ids) - set(raw_cars))]
    return {"cars": cars_out, "removed": removed}, legacy, warnings


# --- 1. discover ----------------------------------------------------------------------------


def _car_status(installed: dict[str, Any] | None, current_builder: str | None) -> tuple[str, bool]:
    """Compute `(status, update_available)` for a car row."""
    if installed is None:
        return "not_installed", False
    inst_builder = installed.get("builder")
    update = bool(current_builder) and inst_builder != current_builder
    if not installed.get("enabled", True):
        return "disabled", update
    if update:
        return "update_available", True
    return "installed", False


def _source_label(source: Any) -> str:
    if getattr(source, "dlc", False):
        return "DLC"
    return str(getattr(source, "game", "") or "").upper() or "?"


def _fh4_roster_cache_stamp(fh4_cars: Path, fh4_db_path: Path) -> dict[str, Any]:
    en_zip = fh4_cars.parent / "stripped" / "stringtables" / "EN.zip"
    archives = []
    for p in sorted(fh4_cars.glob("*.zip"), key=lambda x: x.name.casefold()):
        if p.stem.casefold() == "shared":
            continue
        st = _path_stamp(p)
        archives.append([p.name, st[1] if st else -1, st[2] if st else -1])
    return {
        "db": list(_path_stamp(fh4_db_path) or ()),
        "strings": list(_path_stamp(en_zip) or ()),
        "archives": archives,
    }


def _discover_fh4_cars(
    fh4_cars: Path,
    fh4_db_path: Path,
    cache_dir: Path | None,
    notes: list[str],
) -> list[dict[str, Any]]:
    """Scan FH4 player car archives + SQLite DB + EN.zip, caching metadata under `fh4-roster.json`."""
    from dsfforza.build import _fs
    from dsfforza.build import fh4 as fh4_build
    from dsfforza.formats import fh4_db

    fh4_build.check_shared_inputs(fh4_cars)
    stamp = _fh4_roster_cache_stamp(fh4_cars, fh4_db_path)
    cache_path = (Path(cache_dir) / FH4_ROSTER_CACHE_FILE) if cache_dir is not None else None
    if cache_path is not None:
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == 1 and raw.get("stamp") == stamp:
                cached_cars = raw.get("cars")
                if isinstance(cached_cars, list):
                    return cached_cars
        except (OSError, ValueError):
            pass

    ns = fh4_build.reader()
    strings = fh4_build._strings(fh4_cars)
    discovered: list[dict[str, Any]] = []
    skipped_non_player = 0
    errors = 0

    with fh4_db.connect(fh4_db_path) as db:
        for path in sorted(fh4_cars.glob("*.zip"), key=lambda x: x.name.casefold()):
            if path.stem.casefold() == "shared":
                continue
            try:
                with zipfile.ZipFile(path) as z, contextlib.redirect_stdout(io.StringIO()):
                    scene = fh4_build.scene_file(ns, z, path.stem)
                if not fh4_build._player_scene(scene):
                    skipped_non_player += 1
                    continue
                car = fh4_db.car_row(db, path.stem, scene.ordinal)
                make, model, _ = strings.names(car)
                year, _, _, _ = fh4_db.dimensions(db, car)
                discovered.append(
                    {
                        "media": path.stem,
                        "ordinal": int(scene.ordinal),
                        "make": make.upper(),
                        "model": model.upper(),
                        "year": int(year),
                        "display": f"{year} {make} {model}",
                    }
                )
            except (OSError, ValueError, KeyError, zipfile.BadZipFile, Exception):  # noqa: BLE001
                errors += 1

    if skipped_non_player:
        notes.append(f"FH4: {len(discovered)} player cars ({skipped_non_player} non-player archives skipped)")
    if errors:
        notes.append(f"FH4: skipped {errors} archive(s) with missing or unreadable metadata")

    if cache_path is not None and discovered:
        with contextlib.suppress(OSError):
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "stamp": stamp, "cars": discovered}
            _fs.write_atomic(cache_path, json.dumps(payload, ensure_ascii=False).encode("utf-8"), keep_if_locked=True)
    return discovered


def _build_fh4_roster_rows(
    fh4_cars_list: list[dict[str, Any]],
    fh4_cars_dir: Path,
    fh4_db_path: Path,
    installed_by_key: dict[str, dict[str, Any]],
    current_builder: str | None,
) -> list[dict[str, Any]]:
    from dsfforza.build import dsfcar

    rows: list[dict[str, Any]] = []
    for item in fh4_cars_list:
        media = item["media"]
        key = dsfcar.key_of("FH4", media)
        inst = installed_by_key.get(key)
        status, update_avail = _car_status(inst, current_builder)
        rows.append(
            {
                "key": key,
                "media": media,
                "game": "FH4",
                "games": "FH4",
                "is_dlc": False,
                "source_label": "FH4",
                "where": "FH4",
                "source": {
                    "game": "FH4",
                    "media": media,
                    "ordinal": item["ordinal"],
                    "cars": str(fh4_cars_dir),
                    "db": str(fh4_db_path),
                },
                "make": item["make"],
                "model": item["model"],
                "family": None,
                "display": (inst or {}).get("display") or item["display"],
                "year": item["year"],
                "status": status,
                "installed": inst is not None,
                "enabled": bool(inst["enabled"]) if inst else False,
                "model_id": inst["id"] if inst else None,
                "installed_version": inst["version"] if inst else None,
                "installed_builder": inst["builder"] if inst else None,
                "update_available": update_avail,
                "on_disc": True,
            }
        )
    return rows


def _load_roster_texts(
    chosen_list: list[tuple[Any, Any]],
    isos: list[Path],
    cache_dir: Path | None,
) -> dict[str, dict[str, Any]]:
    from dsfforza.game import gui_assets

    text_inputs = [{"media": c.name, "game": s.game} for c, s in chosen_list]
    if not text_inputs:
        return {}
    ui_key = _ui_cache_key(isos)
    can_use_text_cache = getattr(gui_assets.car_texts, "__module__", "") == "dsfforza.game.gui_assets"
    if can_use_text_cache:
        if _RENDER_CACHE.texts_key != ui_key and cache_dir is not None:
            loaded = _load_car_texts_cache(cache_dir, ui_key)
            if loaded is not None:
                _RENDER_CACHE.texts_key = ui_key
                _RENDER_CACHE.texts = loaded
        if (
            _RENDER_CACHE.texts_key == ui_key
            and _RENDER_CACHE.texts
            and all((str(item["game"]).upper(), item["media"]) in _RENDER_CACHE.texts for item in text_inputs)
        ):
            return {
                item["media"]: _RENDER_CACHE.texts[(str(item["game"]).upper(), item["media"])] for item in text_inputs
            }
    texts = gui_assets.car_texts(text_inputs, isos)
    if texts:
        _RENDER_CACHE.seed_car_texts(text_inputs, texts, ui_key, cache_dir=cache_dir)
    return texts


def _build_roster_rows(
    roster_cars: dict[str, Any],
    isos: list[Path],
    installed_by_key: dict[str, dict[str, Any]],
    current_builder: str | None,
    cache_dir: Path | None = None,
    extra_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Merge discovered Forza cars with installed manager status into UI-ready rows."""
    from dsfforza.build import dsfcar, fm4_dlc, port_car
    from dsfforza.game import gui_assets

    chosen_list: list[tuple[Any, Any]] = []
    for car in sorted(roster_cars.values(), key=lambda c: c.name.lower()):
        if car.kind != "car":
            continue
        try:
            rcar, source = port_car.pick_source(roster_cars, port_car.CarRequest(car.name, None))
        except SystemExit:
            continue
        chosen_list.append((rcar, source))

    texts = _load_roster_texts(chosen_list, isos, cache_dir)

    rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for car, source in chosen_list:
        key = dsfcar.key_of(source.game, car.name)
        seen_keys.add(key)
        t = texts.get(car.name, {})
        pack_make = (
            fm4_dlc.source_make(source, car.name, cache=cache_dir, isos=isos)
            if not t.get("make") and source.dlc
            else None
        )
        fallback_make, fallback_model = port_car.make_model(car.name, make=pack_make)
        make = t.get("make") or fallback_make.upper()
        model = t.get("model") or gui_assets.pretty_model(fallback_model)
        year = car.year if isinstance(car.year, int) else t.get("year")
        display = f"{make.title()} {model}" + (f" ({year})" if year else "")
        inst = installed_by_key.get(key)
        status, update_avail = _car_status(inst, current_builder)
        rows.append(
            {
                "key": key,
                "media": car.name,
                "game": source.game,
                "games": car.games,
                "is_dlc": bool(source.dlc),
                "source_label": _source_label(source),
                "where": source.where,
                "source": dataclasses.asdict(source),
                "make": make,
                "model": model,
                "family": t.get("family"),
                "display": (inst or {}).get("display") or display,
                "year": year,
                "status": status,
                "installed": inst is not None,
                "enabled": bool(inst["enabled"]) if inst else False,
                "model_id": inst["id"] if inst else None,
                "installed_version": inst["version"] if inst else None,
                "installed_builder": inst["builder"] if inst else None,
                "update_available": update_avail,
                "on_disc": True,
            }
        )

    if extra_rows:
        for extra in extra_rows:
            if extra["key"] not in seen_keys:
                seen_keys.add(extra["key"])
                rows.append(extra)

    # Also include installed cars whose Forza source isn't currently mounted so users can manage them.
    for key, inst in sorted(installed_by_key.items()):
        if key in seen_keys:
            continue
        status, update_avail = _car_status(inst, current_builder)
        game = str(inst.get("game") or "").upper() or "?"
        media = str(inst.get("media") or key.rsplit(".", 1)[-1])
        rows.append(
            {
                "key": key,
                "media": media,
                "game": game,
                "games": game,
                "is_dlc": False,
                "source_label": game,
                "where": "Installed only (source not mounted)",
                "source": None,
                "make": str(inst.get("make") or "").upper() or "UNKNOWN",
                "model": str(inst.get("model") or media).upper(),
                "family": None,
                "display": inst.get("display") or media,
                "year": inst.get("year"),
                "status": status,
                "installed": True,
                "enabled": bool(inst["enabled"]),
                "model_id": inst["id"],
                "installed_version": inst["version"],
                "installed_builder": inst["builder"],
                "update_available": update_avail,
                "on_disc": False,
            }
        )
    return rows


def _discover_input_key(game: Path, forza_files: list[str | Path], cache_dir: str | Path) -> Any:
    """Stamp of mounted game & Forza inputs so `discover()` preserves warm caches when unchanged."""
    return (
        os.path.normcase(str(game)),
        _path_stamp(game / "Install" / "dngvehicles.sp"),
        _path_stamp(game / "Install" / "gui.sp"),
        _path_stamp(game / "media" / "Fonts.fchunk"),
        _path_stamp(game / "Locale" / "English" / "global.fchunk"),
        tuple((os.path.normcase(str(Path(raw))), _path_stamp(Path(raw))) for raw in forza_files),
        os.path.normcase(str(Path(cache_dir))),
    )


_BUILDER_VERSION_CACHE: dict[str, Any] = {"key": None, "value": None}


def _resolve_git_dir(repo_root: Path) -> Path | None:
    """Resolve `.git` directory or linked-worktree `gitdir:` pointer file."""
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if text.lower().startswith("gitdir:"):
            raw = text.split(":", 1)[1].strip()
            if raw:
                target = Path(raw)
                resolved = target if target.is_absolute() else (repo_root / target).resolve()
                return resolved if resolved.is_dir() else None
    return None


def _read_builder_version_cached() -> str | None:
    """Cache `builder_version.read()` by repo VERSION / git HEAD & index stamps, bypassing the
    cache whenever `builder_version.read` is patched/mocked in tests."""
    from dsfforza import REPO
    from dsfforza.build import builder_version

    fn = builder_version.read
    if getattr(fn, "__module__", "") != "dsfforza.build.builder_version":
        return fn()
    dot_git = REPO / ".git"
    git_dir = _resolve_git_dir(REPO)
    key = (
        str(REPO),
        _path_stamp(REPO / "VERSION"),
        _path_stamp(dot_git),
        str(git_dir) if git_dir is not None else None,
        _path_stamp(git_dir / "HEAD") if git_dir is not None else None,
        _path_stamp(git_dir / "index") if git_dir is not None else None,
    )
    if _BUILDER_VERSION_CACHE["key"] == key and _BUILDER_VERSION_CACHE["value"] is not None:
        return _BUILDER_VERSION_CACHE["value"]
    val = fn()
    _BUILDER_VERSION_CACHE["key"] = key
    _BUILDER_VERSION_CACHE["value"] = val
    return val


def discover(
    game_dir: str | Path,
    forza_files: list[str | Path],
    cache_dir: str | Path,
) -> dict[str, Any]:
    """Extract derived game data, scan Forza discs/DLC, and merge with installed manager state."""
    from dsfforza.build import fm4_dlc, forza_roster

    started = time.time()
    game = Path(game_dir)
    input_key = _discover_input_key(game, forza_files, cache_dir)
    prev_key = _DISCOVER_CACHE_STATE["input_key"]
    if prev_key is not None and input_key != prev_key:
        _EMBLEM_CACHE.clear()
        _RENDER_CACHE.clear()
        _CLASSIFY_CACHE.clear()
    _DISCOVER_CACHE_STATE["input_key"] = input_key
    runtime = configure_runtime(game, cache_dir)
    isos, packages, discs_info, packs_info, notes = classify_forza_files(forza_files)
    fh4_cars, fh4_db_path, _, fh4_info, fh4_notes = classify_fh4_sources(forza_files)
    notes.extend(fh4_notes)

    with _with_out_paths(cache_dir) as (out_root, cache), _with_dlc_packages(packages):
        prepared = _prepare_game_data(game, isos, out_root, cache, notes)
        valid_packs = forza_roster.unique_packages(packages)
        if valid_packs and isos:
            with contextlib.suppress(Exception):  # noqa: BLE001 - optional FM4 disc may be absent
                fm4_dlc.merged_gamedb(isos, cache, valid_packs, log=notes.append)

        roster_cars: dict[str, Any] = {}
        if isos or valid_packs:
            scanned, scan_notes = forza_roster.roster(isos, packages or None)
            roster_cars = {k: c for k, c in scanned.items() if c.kind == "car"}
            notes.extend(scan_notes)

        installed_summary, legacy_layout, mgr_warnings = read_installed_state(game)
        notes.extend(mgr_warnings)
        installed_by_key = {c["key"]: c for c in installed_summary["cars"]}
        current_builder = _read_builder_version_cached()

        fh4_rows: list[dict[str, Any]] = []
        if fh4_cars is not None and fh4_db_path is not None:
            try:
                if not _is_sqlite_file(fh4_db_path):
                    from dsfforza.formats import fh4_gamedb_crypto

                    fh4_db_path = fh4_gamedb_crypto.ensure_decrypted(fh4_db_path, cache_dir=out_root / "db")
                    if fh4_info is not None:
                        fh4_info["db"] = str(fh4_db_path)
                        fh4_info["db_kind"] = _fh4_db_kind(fh4_db_path)
                fh4_list = _discover_fh4_cars(fh4_cars, fh4_db_path, cache, notes)
                fh4_rows = _build_fh4_roster_rows(fh4_list, fh4_cars, fh4_db_path, installed_by_key, current_builder)
                if fh4_info is not None:
                    fh4_info["cars_found"] = len(fh4_rows)
            except FileNotFoundError as exc:
                if "carbin_importer.py" in str(exc):
                    notes.append(
                        "FH4 discovery skipped: missing pinned ForzaTech carbin_importer.py (d126767b); "
                        "add carbin_importer.py alongside your Forza files."
                    )
                else:
                    notes.append(f"FH4 discovery skipped: {exc}")
            except (ValueError, OSError) as exc:
                notes.append(f"FH4 discovery skipped: {exc}")
        elif fh4_cars is not None:
            notes.append(
                "FH4 media folder found, but no decrypted FH4 SQLite database (.slt/.sqlite) was added; "
                "add a decrypted fh4_gamedb export to discover and build FH4 cars."
            )
        elif fh4_db_path is not None:
            notes.append(
                f"FH4 SQLite database {fh4_db_path.name} found, but no FH4 media/cars folder was added; "
                "add your Forza Horizon 4 folder to discover and build FH4 cars."
            )

        rows = _build_roster_rows(
            roster_cars,
            isos,
            installed_by_key,
            current_builder,
            cache_dir=cache,
            extra_rows=fh4_rows,
        )

    return {
        "ok": True,
        "builder": current_builder,
        "runtime": runtime,
        "prepared": prepared,
        "discs": discs_info,
        "dlc_packs": packs_info,
        "fh4": fh4_info,
        "legacy_layout": legacy_layout,
        "notes": notes,
        "cars": rows,
        "installed_summary": installed_summary,
        "seconds": round(time.time() - started, 2),
    }


# --- 2. prewarm -----------------------------------------------------------------------------


def prewarm(
    game_dir: str | Path,
    forza_files: list[str | Path],
    cache_dir: str | Path,
    *,
    include_backdrop: bool = True,
) -> dict[str, Any]:
    """Build shared caches once before fanning out conversion workers."""
    from dsfforza.build import fm4_dlc, forza_roster, handling_dsf, host_select, port_car
    from dsfforza.convert import engine_sound, glass
    from dsfforza.game import gui_assets

    started = time.time()
    game = Path(game_dir)
    dsf = game / "Install" / "dngvehicles.sp"
    runtime = configure_runtime(game, cache_dir)
    isos, packages, discs_info, _, notes = classify_forza_files(forza_files)
    timings: dict[str, float] = {}
    caches: list[str] = []

    with _with_out_paths(cache_dir) as (out_root, cache), _with_dlc_packages(packages):
        t0 = time.time()
        _prepare_game_data(game, isos, out_root, cache, notes)
        valid_packs = forza_roster.unique_packages(packages)
        if valid_packs and isos:
            with contextlib.suppress(Exception):  # noqa: BLE001 - FM4 disc optional
                fm4_dlc.merged_gamedb(isos, cache, valid_packs, log=notes.append)
        timings["game_data"] = round(time.time() - t0, 2)

        disc_games = sorted({str(d["game"]).upper() for d in discs_info if d.get("game")})
        if disc_games and isos:
            t0 = time.time()
            for game_name in disc_games:
                if port_car.extract_trim_media(isos, game_name, cache) is not None:
                    caches.append(f"{game_name.lower()}/trim_media")
            timings["trim_media"] = round(time.time() - t0, 2)
            t0 = time.time()
            extracted_dash: list[str] = []
            for game_name in disc_games:
                if port_car.extract_dash_media(isos, game_name, cache) is not None:
                    extracted_dash.append(f"{game_name.lower()}/dash_media")
            if extracted_dash:
                timings["dash_media"] = round(time.time() - t0, 2)
                caches.extend(extracted_dash)

        if dsf.is_file():
            t0 = time.time()
            host_select.survey(dsf, lua=host_select.DEFAULT_LUA, cache=host_select.SURVEY_CACHE)
            timings["host_survey"] = round(time.time() - t0, 2)
            caches.append("host-survey.json")

            t0 = time.time()
            handling_dsf.load_fleet(dsf, lua=host_select.DEFAULT_LUA)
            timings["dsf_fleet"] = round(time.time() - t0, 2)
            caches.append("dsf-fleet.json")

            t0 = time.time()
            engine_sound.vanilla_index(dsf, cache=engine_sound.CACHE / "vanilla-banks.json")
            timings["vanilla_banks"] = round(time.time() - t0, 2)
            caches.append("sound/vanilla-banks.json")

            t0 = time.time()
            with dsf.open("rb") as stream:
                for donor in glass.donor_library(stream).sets:
                    _ = donor.rim
            timings["glass_donors"] = round(time.time() - t0, 2)
            caches.append("glass-donors")

        gui_sp = game / "Install" / "gui.sp"
        fonts = game / "media" / "Fonts.fchunk"
        if include_backdrop and gui_sp.is_file() and fonts.is_file() and dsf.is_file():
            t0 = time.time()
            gui_assets.vanilla_backdrop(gui_sp, jobs=1)
            timings["backdrop"] = round(time.time() - t0, 2)
            caches.append("gui/backdrop-v3")

    return {
        "ok": True,
        "runtime": runtime,
        "caches": caches,
        "timings": timings,
        "notes": notes,
        "seconds": round(time.time() - started, 2),
    }


def prewarm_plan(
    game_dir: str | Path,
    forza_files: list[str | Path],
    cache_dir: str | Path,
    *,
    include_backdrop: bool = True,
) -> dict[str, Any]:
    """Prepare shared game data once and list independent cache tasks + whether backdrop-v3 is cold."""
    from dsfforza.build import fm4_dlc, forza_roster
    from dsfforza.game import gui_assets

    started = time.time()
    game = Path(game_dir)
    dsf = game / "Install" / "dngvehicles.sp"
    gui_sp = game / "Install" / "gui.sp"
    fonts = game / "media" / "Fonts.fchunk"
    runtime = configure_runtime(game, cache_dir)
    isos, packages, discs_info, _, notes = classify_forza_files(forza_files)
    tasks: list[str] = []
    backdrop_needed = False
    backdrop_cached = False

    with _with_out_paths(cache_dir) as (out_root, cache), _with_dlc_packages(packages):
        _prepare_game_data(game, isos, out_root, cache, notes)
        valid_packs = forza_roster.unique_packages(packages)
        if valid_packs and isos:
            with contextlib.suppress(Exception):  # noqa: BLE001 - FM4 disc optional
                fm4_dlc.merged_gamedb(isos, cache, valid_packs, log=notes.append)

        disc_games = sorted({str(d["game"]).upper() for d in discs_info if d.get("game")})
        if disc_games and isos:
            for game_name in disc_games:
                tasks.append(f"trim_media:{game_name}")
                tasks.append(f"dash_media:{game_name}")

        if dsf.is_file():
            tasks.extend(["host_survey", "dsf_fleet", "vanilla_banks", "glass_donors"])

        if include_backdrop and gui_sp.is_file() and fonts.is_file() and dsf.is_file():
            cdir = gui_assets.CACHE
            expected_meta = gui_assets._backdrop_cache_meta(gui_sp, dsf, fonts)
            cached = gui_assets._load_backdrop_cache(cdir, expected_meta)
            if cached is not None:
                img, cov = cached
                gui_assets._filled_backdrop(cdir, img, cov)
                backdrop_cached = True
            else:
                backdrop_needed = True

    return {
        "ok": True,
        "runtime": runtime,
        "tasks": tasks,
        "backdrop_needed": backdrop_needed,
        "backdrop_cached": backdrop_cached,
        "notes": notes,
        "seconds": round(time.time() - started, 2),
    }


def prewarm_task(
    game_dir: str | Path,
    forza_files: list[str | Path],
    cache_dir: str | Path,
    task: str,
) -> dict[str, Any]:
    """Execute one independent prewarm cache task on any worker in the pool."""
    from dsfforza.build import handling_dsf, host_select, port_car
    from dsfforza.convert import engine_sound, glass

    started = time.time()
    game = Path(game_dir)
    dsf = game / "Install" / "dngvehicles.sp"
    configure_runtime(game, cache_dir)
    isos, packages, _, _, _ = classify_forza_files(forza_files)
    cache_files: list[str] = []
    cache_dirs: list[str] = []
    built = False

    with _with_out_paths(cache_dir) as (_out_root, cache), _with_dlc_packages(packages):
        if task == "host_survey":
            if dsf.is_file():
                host_select.survey(dsf, lua=host_select.DEFAULT_LUA, cache=host_select.SURVEY_CACHE)
                cache_files.append("cache/host-survey.json")
                built = True
        elif task == "dsf_fleet":
            if dsf.is_file():
                handling_dsf.load_fleet(dsf, lua=host_select.DEFAULT_LUA)
                cache_files.append("cache/dsf-fleet.json")
                built = True
        elif task == "vanilla_banks":
            if dsf.is_file():
                engine_sound.vanilla_index(dsf, cache=engine_sound.CACHE / "vanilla-banks.json")
                cache_files.append("cache/sound/vanilla-banks.json")
                built = True
        elif task == "glass_donors":
            if dsf.is_file():
                with dsf.open("rb") as stream:
                    for donor in glass.donor_library(stream).sets:
                        _ = donor.rim
                cache_dirs.append("cache/glass-donors")
                built = True
        elif task.startswith("trim_media:"):
            game_name = task.split(":", 1)[1].upper()
            if isos and port_car.extract_trim_media(isos, game_name, cache) is not None:
                cache_dirs.append(f"cache/{game_name.lower()}/trim_media")
                built = True
        elif task.startswith("dash_media:"):
            game_name = task.split(":", 1)[1].upper()
            if isos and port_car.extract_dash_media(isos, game_name, cache) is not None:
                cache_dirs.append(f"cache/{game_name.lower()}/dash_media")
                built = True
        else:
            raise ValueError(f"unknown prewarm task: {task!r}")

    return {
        "ok": True,
        "task": task,
        "built": built,
        "cache_files": cache_files,
        "cache_dirs": cache_dirs,
        "seconds": round(time.time() - started, 2),
    }


def _pack_bool_masks(masks: list[Any] | Any) -> bytes:
    """Bit-pack a sequence of `(H, W)` boolean masks into contiguous bytes (`ceil(H*W/8)` per mask)."""
    import numpy as np

    return b"".join(np.packbits(np.asarray(m, dtype=np.uint8).ravel()).tobytes() for m in masks)


def _unpack_bool_masks(buf: bytes, count: int, height: int, width: int) -> list[Any]:
    """Inverse of `_pack_bool_masks` returning `count` `(H, W)` bool ndarrays."""
    import numpy as np

    bits = height * width
    stride = (bits + 7) // 8
    raw = np.frombuffer(buf, dtype=np.uint8)
    out = []
    for i in range(count):
        chunk = raw[i * stride : (i + 1) * stride]
        out.append(np.unpackbits(chunk)[:bits].reshape(height, width).astype(bool))
    return out


def backdrop_prepare(
    game_dir: str | Path,
    cache_dir: str | Path,
    *,
    include_dds: bool = True,
) -> dict[str, Any]:
    """Prepare shared inputs for parallel `backdrop-v3` silhouette fitting across the worker pool.

    Precomputes bit-packed `obs_car_bits` and `obs_valid_bits` from the already-decoded pictures
    so `backdrop_chunk` workers skip redundant DDS decoding and `ref_rgb` transfers.
    """
    import numpy as np

    from dsfforza.game import gui_assets

    started = time.time()
    game = Path(game_dir)
    dsf = game / "Install" / "dngvehicles.sp"
    gui_sp = game / "Install" / "gui.sp"
    fonts = game / "media" / "Fonts.fchunk"
    configure_runtime(game, cache_dir)
    _BACKDROP_STATE.clear()

    with _with_out_paths(cache_dir):
        if not gui_sp.exists():
            raise FileNotFoundError(gui_sp)
        if not gui_assets.VEHICLE_STATS_LUA.exists():
            raise FileNotFoundError(f"{gui_assets.VEHICLE_STATS_LUA} missing")
        if not dsf.exists():
            raise FileNotFoundError(dsf)

        cdir = gui_assets.CACHE
        expected_meta = gui_assets._backdrop_cache_meta(gui_sp, dsf, fonts)
        cached = gui_assets._load_backdrop_cache(cdir, expected_meta)
        if cached is not None:
            img, cov = cached
            gui_assets._filled_backdrop(cdir, img, cov)
            return {"ok": True, "cached": True, "count": 0, "seconds": round(time.time() - started, 2)}

        pics = gui_assets._vanilla_picture_records(gui_sp)
        if not pics:
            w, h = gui_assets.PICTURE_SIZE
            raise RuntimeError(f"no {w}x{h} vanilla pictures found in {gui_sp}")

        by_pic_sids: dict[str, list[int]] = {}
        by_pic_glyph: dict[str, tuple[int, int]] = {}
        for sid, fields in sorted(gui_assets.vanilla_stats().items()):
            name = str(fields.get("Picture1", "")).strip('"')
            if not name:
                continue
            by_pic_sids.setdefault(name, []).append(sid)
            if fields.get("Manufacturer", "").isdigit() and fields.get("Model", "").isdigit():
                by_pic_glyph.setdefault(name, (int(fields["Manufacturer"]), int(fields["Model"])))

        makers = [by_pic_glyph.get(name, (-1, -1))[0] for name, _, _ in pics]
        ref_rgb, ref_known = gui_assets._multi_maker_dxt5_ref([dds for _, dds, _ in pics], makers)
        glyph_masks, _, _ = gui_assets._vanilla_glyph_masks(pics, by_pic_glyph, fonts=fonts)

        sids_list = [by_pic_sids.get(name, []) for name, _, _ in pics]
        obs_car_list = []
        obs_valid_list = []
        for (_, _, im), gm in zip(pics, glyph_masks, strict=True):
            oc, ov = gui_assets._compute_backdrop_obs(im, gm, ref_rgb, ref_known)
            obs_car_list.append(oc)
            obs_valid_list.append(ov)
        h, w = pics[0][2].shape[:2]
        ref_id = f"{time.time_ns()}-{len(pics)}"

        _BACKDROP_STATE.update(
            pics=pics,
            glyph_masks=glyph_masks,
            expected_meta=expected_meta,
            cache_dir=str(cache_dir),
            cdir=cdir,
            height=h,
            width=w,
            ref_id=ref_id,
        )
        res: dict[str, Any] = {
            "ok": True,
            "cached": False,
            "ref_id": ref_id,
            "count": len(pics),
            "width": w,
            "height": h,
            "sids_list": sids_list,
            "obs_car_bits": _pack_bool_masks(obs_car_list),
            "obs_valid_bits": _pack_bool_masks(obs_valid_list),
            "seconds": round(time.time() - started, 2),
        }
        if include_dds:
            dds_list = [dds for _, dds, _ in pics]
            res["dds_lengths"] = [len(d) for d in dds_list]
            res["dds_blob"] = b"".join(dds_list)
            res["glyph_bits"] = _pack_bool_masks(glyph_masks)
            res["ref_rgb_bytes"] = np.ascontiguousarray(ref_rgb, dtype=np.int16).tobytes()
            res["ref_known_bytes"] = np.packbits(np.asarray(ref_known, dtype=np.uint8).ravel()).tobytes()
        return res


def backdrop_chunk(
    game_dir: str | Path,
    cache_dir: str | Path,
    indices: list[int],
    sids_list: list[list[int]],
    dds_blob: bytes | None,
    dds_lengths: list[int] | None,
    glyph_bits: bytes | None,
    width: int,
    height: int,
    *,
    ref_rgb_bytes: bytes | None = None,
    ref_known_bytes: bytes | None = None,
    ref_id: str | None = None,
    obs_car_bits: bytes | None = None,
    obs_valid_bits: bytes | None = None,
) -> dict[str, Any]:
    """Fit 3D silhouettes for a slice of the 142 vanilla pictures on any worker in the pool."""
    import numpy as np

    from dsfforza.formats import dds as dds_fmt
    from dsfforza.game import gui_assets

    started = time.time()
    game = Path(game_dir)
    dsf = game / "Install" / "dngvehicles.sp"
    configure_runtime(game, cache_dir)

    dilated_masks = []
    recalls: list[float] = []
    if obs_car_bits is not None and obs_valid_bits is not None:
        obs_cars = _unpack_bool_masks(obs_car_bits, len(indices), height, width)
        obs_valids = _unpack_bool_masks(obs_valid_bits, len(indices), height, width)
        for sids, oc, ov in zip(sids_list, obs_cars, obs_valids, strict=True):
            dilated, recall = gui_assets._fit_backdrop_car_obs(dsf, sids, oc, ov)
            dilated_masks.append(dilated)
            recalls.append(float(recall))
    else:
        if ref_rgb_bytes is not None and ref_known_bytes is not None:
            ref_rgb = np.frombuffer(ref_rgb_bytes, dtype=np.int16).reshape(height, width, 3).copy()
            ref_known = (
                np.unpackbits(np.frombuffer(ref_known_bytes, dtype=np.uint8))[: height * width]
                .reshape(height, width)
                .astype(bool)
            )
            _BACKDROP_CHUNK_REF.update(ref_id=ref_id, sp=dsf, ref_rgb=ref_rgb, ref_known=ref_known)
            gui_assets._init_backdrop_worker(dsf, ref_rgb, ref_known)
        elif _BACKDROP_CHUNK_REF.get("ref_id") == ref_id and _BACKDROP_CHUNK_REF.get("sp") == dsf:
            if gui_assets._BACKDROP_WORKER.get("sp") != dsf:
                gui_assets._init_backdrop_worker(dsf, _BACKDROP_CHUNK_REF["ref_rgb"], _BACKDROP_CHUNK_REF["ref_known"])
        else:
            raise ValueError("backdrop_chunk requires ref_rgb_bytes and ref_known_bytes on first call for ref_id")

        assert dds_blob is not None and dds_lengths is not None and glyph_bits is not None
        glyph_masks = _unpack_bool_masks(glyph_bits, len(indices), height, width)
        pos = 0
        for k, (sids, dds_len) in enumerate(zip(sids_list, dds_lengths, strict=True)):
            dds_bytes = dds_blob[pos : pos + dds_len]
            pos += dds_len
            w_dec, h_dec, px = dds_fmt.decode_dds(dds_bytes)
            im = np.frombuffer(bytes(px), dtype=np.uint8).reshape(h_dec, w_dec, 4)
            dilated, recall = gui_assets._fit_backdrop_car((sids, im, glyph_masks[k]))
            dilated_masks.append(dilated)
            recalls.append(float(recall))

    return {
        "ok": True,
        "indices": list(indices),
        "recalls": recalls,
        "packed_masks": _pack_bool_masks(dilated_masks),
        "seconds": round(time.time() - started, 2),
    }


def backdrop_finalize(
    indices: list[int],
    recalls: list[float],
    packed_masks: bytes,
) -> dict[str, Any]:
    """Merge all chunk masks in index order and write the bit-exact `backdrop-v3` cache files."""
    import numpy as np

    from dsfforza.game import gui_assets

    started = time.time()
    if not _BACKDROP_STATE:
        raise RuntimeError("backdrop_finalize called without active backdrop_prepare state")
    try:
        pics = _BACKDROP_STATE["pics"]
        glyph_masks = _BACKDROP_STATE["glyph_masks"]
        expected_meta = _BACKDROP_STATE["expected_meta"]
        cache_dir = _BACKDROP_STATE["cache_dir"]
        h = _BACKDROP_STATE["height"]
        w = _BACKDROP_STATE["width"]
        n = len(pics)
        if len(indices) != n or len(recalls) != n:
            raise ValueError(f"expected {n} backdrop results, got {len(indices)}")

        chunk_masks = _unpack_bool_masks(packed_masks, n, h, w)
        ordered_masks: list[Any] = [None] * n
        ordered_recalls: list[float] = [0.0] * n
        for idx, rec, mask in zip(indices, recalls, chunk_masks, strict=True):
            ordered_masks[idx] = mask
            ordered_recalls[idx] = float(rec)
        if any(m is None for m in ordered_masks):
            raise ValueError("incomplete backdrop chunk indices")

        with _with_out_paths(cache_dir):
            cdir = gui_assets.CACHE
            arr = np.stack([im for _, _, im in pics])
            keep = np.array([rec >= gui_assets.BACKDROP_FIT_RECALL for rec in ordered_recalls], bool)
            if not keep.any():
                raise RuntimeError(
                    f"no vanilla picture reached backdrop fit recall >= {gui_assets.BACKDROP_FIT_RECALL}"
                )
            masks = np.stack([ordered_masks[i] | glyph_masks[i] for i in range(n)])
            img, coverage = gui_assets.recover_backdrop_from_masks(
                arr[keep], masks[keep], gui_assets.PANEL, fill_unknown=False
            )
            gui_assets._save_backdrop_cache(cdir, img, coverage, expected_meta)
            gui_assets._filled_backdrop(cdir, img, coverage, rebuild=True)

        return {"ok": True, "count": n, "kept": int(keep.sum()), "seconds": round(time.time() - started, 2)}
    finally:
        _BACKDROP_STATE.clear()


def backdrop_abort() -> dict[str, Any]:
    """Release any in-progress parallel backdrop state after cancellation or error."""
    _BACKDROP_STATE.clear()
    _BACKDROP_CHUNK_REF.clear()
    return {"ok": True}


# --- 3. build_car ---------------------------------------------------------------------------


def _run_worker_with_fallbacks(
    base_job: dict[str, Any],
    work_dir: Path,
    log_buf: io.StringIO,
) -> tuple[dict[str, Any], str | None]:
    """Run `port_batch.worker` with the same fallback ladder as `port_batch.run_workers`."""
    from dsfforza.build import port_batch

    job = dict(base_job)
    fallback: str | None = None
    for _attempt in range(4):
        job_path = work_dir / f"{job['media']}.job.json"
        job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = log_buf
        try:
            code = port_batch.worker(job_path)
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        report_path = Path(job["report"])
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {"ok": False}
        if code == 0 and report.get("ok"):
            return report, fallback
        fb = port_batch.fallback_for(report, list(job["port_options"]))
        if fb is None:
            return report, fallback
        new_opts, why = fb
        job = {**job, "port_options": new_opts, "fallback": why}
        fallback = why
        log_buf.write(f"\n[web-builder] retrying {job['media']} {why}\n")
    return report, fallback


def _render_car_images(
    entry: dict[str, Any],
    dsf: Path,
    chunk_path: Path,
    game_dir: Path,
    isos: list[Path],
    *,
    render_picture: bool,
    render_preview_png: bool = True,
    cache_dir: Path | None = None,
) -> tuple[dict[str, str | int | None], str, dict[str, bytes], bytes | None]:
    """Render badge, plate, emblem, and garage picture DDS (+ optional preview PNG) for one car."""
    from dsfforza.build import dsfcar
    from dsfforza.formats import xds
    from dsfforza.game import gui_assets

    gui_sp = game_dir / "Install" / "gui.sp"
    fonts_path = game_dir / "media" / "Fonts.fchunk"
    template = _RENDER_CACHE.get_template(gui_sp)
    ui, ui_key = _RENDER_CACHE.get_ui(isos)
    t = _RENDER_CACHE.get_car_text(entry, isos, ui_key, cache_dir=cache_dir)
    group = gui_assets.dsf_make(t["make"], t["model"])

    logo_img = (
        _RENDER_CACHE.get_logo(ui, group.title())
        or _RENDER_CACHE.get_logo(ui, group)
        or _RENDER_CACHE.get_logo(ui, t["make"].title())
        or _RENDER_CACHE.get_logo(ui, t["make"])
    )
    badge_img = gui_assets.badge_glyph(logo_img or gui_assets.maker_badge(group))
    plate_img = gui_assets.nameplate(t["model"])
    plate_img.kind = "plate"
    emblem_bytes = _RENDER_CACHE.get_emblem(ui, ui_key, template, _RENDER_CACHE.template_key, game=entry.get("game"))

    images: dict[str, bytes] = {
        dsfcar.BADGE: xds.png_bytes(badge_img.w, badge_img.h, bytearray(badge_img.px)),
        dsfcar.PLATE: xds.png_bytes(plate_img.w, plate_img.h, bytearray(plate_img.px)),
    }
    if not dsfcar.emblem_problems(emblem_bytes):
        images[dsfcar.EMBLEM] = emblem_bytes

    preview_png: bytes | None = None
    if render_picture and gui_sp.is_file() and fonts_path.is_file():
        backdrop = _RENDER_CACHE.get_backdrop(gui_sp, dsf, fonts_path)
        locale_eng = game_dir / "Locale" / "English" / "global.fchunk"
        makes, models, norm_models = _RENDER_CACHE.get_vanilla_codes(locale_eng)
        font_sheet, font_records = _RENDER_CACHE.get_fonts(fonts_path)

        pic_badge = (
            gui_assets.vanilla_glyph(font_sheet, font_records, makes[group][0], "badge") if group in makes else None
        )
        if pic_badge is None:
            pic_badge = badge_img
        stock = gui_assets.stock_model(models, group, t["model"], norm_models)
        pic_plate = gui_assets.vanilla_glyph(font_sheet, font_records, stock[0], "plate") if stock else None
        if pic_plate is None:
            pic_plate = plate_img

        rendered = gui_assets.render_car((dsf, chunk_path), entry["spool_id"])
        picture = gui_assets.compose_picture(rendered, pic_badge, pic_plate, backdrop)
        images[dsfcar.PICTURE] = gui_assets.picture_dds(picture, template)
        if render_preview_png:
            if getattr(xds.png_bytes, "__module__", "") != "dsfforza.formats.xds":
                preview_png = xds.png_bytes(picture.w, picture.h, gui_assets.preview_rgba(picture))
            else:
                from PIL import Image as PilImage

                buf = io.BytesIO()
                PilImage.frombytes("RGBA", (picture.w, picture.h), bytes(gui_assets.preview_rgba(picture))).save(
                    buf, format="PNG", compress_level=1
                )
                preview_png = buf.getvalue()

    return t, group, images, preview_png


class _ParsedCarSp:
    """Single-pass shallow parse result for `car.sp` backed by `dsfcar.inspect_car_sp`."""

    __slots__ = ("needs_hubs", "parse_error", "root", "sha256", "shader_uids", "summary", "version", "version_error")

    def __init__(self, summary: Any, digest: str) -> None:
        self.summary = summary
        self.root = summary.root
        self.parse_error = summary.parse_error
        self.version = summary.version
        self.version_error = summary.version_error
        self.shader_uids = set(summary.shader_uids)
        self.needs_hubs = summary.needs_rear_hubs
        self.sha256 = digest


def _parse_car_sp_once(car_sp: bytes) -> _ParsedCarSp:
    """Shallow direct-byte parse of `car.sp` via `dsfcar.inspect_car_sp` plus single SHA-256."""
    from dsfforza.build import dsfcar

    digest = dsfcar.sha256(car_sp)
    summary = dsfcar.inspect_car_sp(car_sp, car_sha256=digest)
    return _ParsedCarSp(summary, digest)


def _shader_problems_from_parsed(
    car_sp: bytes,
    parsed: _ParsedCarSp,
    requires: Any = None,
    *,
    include_retired: bool = True,
) -> list[str]:
    """Delegate directly to `dsfcar._shader_problems()` using the cached shallow `CarSpSummary`."""
    from dsfforza.build import dsfcar

    return dsfcar._shader_problems(car_sp, requires, include_retired=include_retired, summary=parsed.summary)


def _car_sp_problems_from_parsed(
    car_sp: bytes,
    parsed: _ParsedCarSp,
    model_id: int | None,
    host: int | None,
) -> list[str]:
    """Delegate directly to `dsfcar.car_sp_problems()` using the cached shallow `CarSpSummary`."""
    from dsfforza.build import dsfcar

    return dsfcar.car_sp_problems(car_sp, model_id, host, summary=parsed.summary)


def _shader_requirements_from_parsed(car_sp: bytes, parsed: _ParsedCarSp) -> list[str]:
    """Delegate directly to `dsfcar.shader_requirements()` using the cached shallow `CarSpSummary`."""
    from dsfforza.build import dsfcar

    return dsfcar.shader_requirements(car_sp, summary=parsed.summary)


def _validate_car_members(
    manifest: dict[str, Any],
    car_sp: bytes,
    members: dict[str, bytes],
    *,
    parsed: _ParsedCarSp | None = None,
) -> list[str]:
    """Validate finalized manifest and in-memory package members with full `dsfcar.validate` parity."""
    from dsfforza.build import dsfcar

    out = [f"unexpected member {n!r}" for n in members if n not in dsfcar.MEMBERS]
    if dsfcar.MANIFEST not in members or dsfcar.CAR not in members:
        return [*out, f"{dsfcar.MANIFEST} and {dsfcar.CAR} are required"]
    out += dsfcar.manifest_problems(manifest)
    sp_parsed = parsed if parsed is not None else _parse_car_sp_once(car_sp)
    car = manifest.get("car")
    if isinstance(car, dict):
        if car.get("sha256") != sp_parsed.sha256:
            out.append(f"{dsfcar.CAR}: SHA-256 differs from the manifest's")
        mid = car.get("model_id") if dsfcar._is_int(car.get("model_id")) else None
        host = car.get("host") if dsfcar._is_int(car.get("host")) else None
        out += _car_sp_problems_from_parsed(car_sp, sp_parsed, mid, host)
    out += _shader_problems_from_parsed(
        car_sp, sp_parsed, manifest.get("requires"), include_retired=not isinstance(car, dict)
    )
    images = manifest.get("images", {})
    listed = set(images.values()) if isinstance(images, dict) else set()
    out += [f"images names {m}, which the zip doesn't hold" for m in sorted(listed) if m not in members]
    out += [
        f"{m} is in the zip but not in images"
        for m in dsfcar.IMAGE_MEMBERS.values()
        if m in members and m not in listed
    ]
    for member in (dsfcar.BADGE, dsfcar.PLATE):
        if member in members:
            out += dsfcar._glyph_problems(member, members[member])
    if dsfcar.PICTURE in members:
        out += dsfcar._picture_problems(members[dsfcar.PICTURE])
    if dsfcar.EMBLEM in members:
        out += dsfcar.emblem_problems(members[dsfcar.EMBLEM])
    return out


def _assemble_car_package(
    entry: dict[str, Any],
    t: dict[str, Any],
    group: str,
    car_sp: bytes,
    images: dict[str, bytes],
    *,
    version: int,
    builder: str | None,
    model_id: int | None = None,
    parsed: _ParsedCarSp | None = None,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build, finalize, validate, and return `(manifest, members)` without ZIP packing."""
    from dsfforza.build import dsfcar

    parsed = parsed if parsed is not None else _parse_car_sp_once(car_sp)
    requires = list(dsfcar.PIPELINE_REQUIRES)
    requires.extend(_shader_requirements_from_parsed(car_sp, parsed))

    source_info: dict[str, Any] = {"pipeline": "dsfforza", "game": entry["game"], "media": entry["media"]}
    if builder:
        source_info["builder"] = builder

    bars = (entry.get("handling") or {}).get("bars") or {}
    raw_year = entry.get("year")
    year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else t.get("year")
    manifest: dict[str, Any] = {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": dsfcar.key_of(entry["game"], entry["media"]),
        "version": version,
        "car": {
            "file": dsfcar.CAR,
            "sha256": parsed.sha256,
            "model_id": entry["spool_id"] if model_id is None else model_id,
            "host": entry["host"],
        },
        "names": {
            "display": entry["name"],
            "make": t["make"],
            "model": t["model"],
            "family": t["family"],
            "year": year,
            "maker_group": group,
        },
        "garage": {k.lower(): v for k, v in bars.items() if k.lower() in dsfcar.GARAGE_KEYS},
        "images": {k: v for k, v in dsfcar.IMAGE_MEMBERS.items() if v in images},
        "requires": requires,
        "source": source_info,
    }
    sound_host = (entry.get("sound") or {}).get("sound_host")
    if isinstance(sound_host, int) and not isinstance(sound_host, bool):
        manifest["car"]["sound_host"] = sound_host

    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    final_manifest = manifest

    members: dict[str, bytes] = {
        dsfcar.MANIFEST: manifest_bytes,
        dsfcar.CAR: car_sp,
    }
    for name in sorted(images):
        members[name] = images[name]

    problems = _validate_car_members(final_manifest, car_sp, members, parsed=parsed)
    if problems:
        raise ValueError(f"packed .dsfcar failed validation: {'; '.join(problems)}")
    return final_manifest, members


def _pack_single_dsfcar(
    entry: dict[str, Any],
    t: dict[str, Any],
    group: str,
    car_sp: bytes,
    images: dict[str, bytes],
    out_path: Path | None,
    *,
    version: int,
    builder: str | None,
    model_id: int | None = None,
    parsed: _ParsedCarSp | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Assemble, validate, pack into a stored `.dsfcar` ZIP, and return `(manifest, dsfcar_bytes)`."""
    from dsfforza.build import dsfcar

    final_manifest, members = _assemble_car_package(
        entry,
        t,
        group,
        car_sp,
        images,
        version=version,
        builder=builder,
        model_id=model_id,
        parsed=parsed,
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            comp = zipfile.ZIP_DEFLATED if name == dsfcar.EMBLEM else zipfile.ZIP_STORED
            z.writestr(name, data, compress_type=comp)
    dsfcar_bytes = buf.getvalue()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(dsfcar_bytes)
    return final_manifest, dsfcar_bytes


_BUILD_CAR_GC_STATE = [0]
_BUILD_CAR_GC_INTERVAL = 4


def _remember_verified_summary(summary: Any) -> None:
    digest = getattr(summary, "car_sp_sha256", "")
    if not digest or summary.defined_uids is None or summary.sound_ids is None:
        return
    if len(_VERIFIED_CAR_SP_SUMMARIES) >= _VERIFIED_SUMMARY_MAX:
        _VERIFIED_CAR_SP_SUMMARIES.pop(next(iter(_VERIFIED_CAR_SP_SUMMARIES)))
    _VERIFIED_CAR_SP_SUMMARIES[digest] = summary


def _build_and_compress_car_sp(
    chunk_path: Path,
    host: int,
    dsf: Path,
    compression: str,
    *,
    vsct_override: Any = None,
) -> tuple[int, bytes, _ParsedCarSp]:
    """Build `car.sp`, inspect plain bytes (including UIDs/sound IDs) before compressing, and return `(model_id, car_sp, parsed)`."""
    from dsfforza.build import car_compression, car_package, dsfcar

    car_model_id, car_sp = car_package.make_bytes(chunk_path, None, host, dsf, vsct_override=vsct_override)
    plain_summary = dsfcar.inspect_car_sp(car_sp, collect_uids=True, collect_sound_ids=True)
    if compression != "off":
        # Pyodide benchmark in #1312: F1 + Zstd-6 encodes at ~71 MiB/s in WASM.
        level = 6 if compression in ("zstd-f1", "zstd") else None
        car_sp = car_compression.compress_car_sp(car_sp, compression, level=level)
        digest = dsfcar.sha256(car_sp)
        summary = dsfcar.compressed_summary_from_plain(plain_summary, car_sp, car_sha256=digest)
    else:
        digest = plain_summary.car_sp_sha256 or dsfcar.sha256(car_sp)
        summary = plain_summary
    _remember_verified_summary(summary)
    return car_model_id, car_sp, _ParsedCarSp(summary, digest)


def _render_fh4_car_images(
    spec: Any,
    dsf: Path,
    chunk_path: Path,
    game_dir: Path,
    fh4_cars: Path,
    fh4_db_path: Path | None,
    *,
    render_picture: bool,
    render_preview_png: bool = True,
) -> tuple[str, dict[str, bytes], bytes | None]:
    """Render FH4 badge, nameplate, emblem, and garage picture DDS (+ optional preview PNG)."""
    from dsfforza.build import dsfcar
    from dsfforza.build import fh4 as fh4_build
    from dsfforza.formats import fh4_db, xds
    from dsfforza.game import fh4_badges, game_paths, gui_assets

    gui_sp = game_paths.vanilla(game_dir / "Install" / "gui.sp", quiet=True)
    fonts_path = game_paths.vanilla(game_dir / "media" / "Fonts.fchunk", quiet=True)
    template = _RENDER_CACHE.get_template(gui_sp)
    group = gui_assets.dsf_make(spec.make, spec.model)

    icons: tuple[str, ...] = ()
    if fh4_db_path is not None:
        with fh4_db.connect(fh4_db_path) as db:
            icons = fh4_db.maker_icons(db, spec.media, spec.ordinal)
    logo = fh4_badges.maker_logo(fh4_cars, icons)
    badge_img = gui_assets.badge_glyph(logo or gui_assets.maker_badge(group))
    plate_face = _RENDER_CACHE.get_fh4_plate_face(fh4_cars.parent / "ui" / "Fonts.zip")
    plate_img = gui_assets.nameplate(spec.model, face=plate_face)
    plate_img.kind = "plate"
    emblem_bytes = _RENDER_CACHE.get_fh4_emblem(fh4_cars, template, _RENDER_CACHE.template_key)

    images: dict[str, bytes] = {
        dsfcar.BADGE: dsfcar._png_bytes(badge_img),
        dsfcar.PLATE: dsfcar._png_bytes(plate_img),
        dsfcar.EMBLEM: emblem_bytes,
    }

    preview_png: bytes | None = None
    if render_picture and gui_sp.is_file() and fonts_path.is_file():
        backdrop = _RENDER_CACHE.get_backdrop(gui_sp, dsf, fonts_path)
        rendered = gui_assets.render_car((dsf, chunk_path), fh4_build.SPOOL)
        picture = gui_assets.compose_picture(rendered, badge_img, plate_img, backdrop)
        images[dsfcar.PICTURE] = gui_assets.picture_dds(picture, template)
        if render_preview_png:
            if getattr(xds.png_bytes, "__module__", "") != "dsfforza.formats.xds":
                preview_png = xds.png_bytes(picture.w, picture.h, gui_assets.preview_rgba(picture))
            else:
                from PIL import Image as PilImage

                buf = io.BytesIO()
                PilImage.frombytes("RGBA", (picture.w, picture.h), bytes(gui_assets.preview_rgba(picture))).save(
                    buf, format="PNG", compress_level=1
                )
                preview_png = buf.getvalue()

    return group, images, preview_png


def _fh4_error_result(
    key: str,
    media: str,
    started: float,
    error: str,
    *,
    tb: str | None = None,
    log: str = "",
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "key": key,
        "media": media,
        "game": "FH4",
        "dsfcar_bytes": None,
        "dsfcar_size": 0,
        "members": None,
        "picture_png_bytes": None,
        "manifest": None,
        "report": None,
        "seconds": round(time.time() - started, 1),
        "error": error,
        "log": log,
    }
    if tb is not None:
        out["traceback"] = tb
    return out


def _resolve_fh4_spec(fh4_cars: Path, fh4_db_path: Path, media: str) -> Any:
    from dsfforza.build import fh4 as fh4_build
    from dsfforza.formats import fh4_db

    ns = fh4_build.reader()
    strings = fh4_build._strings(fh4_cars)
    with fh4_db.connect(fh4_db_path) as db:
        spec_dict, _ = fh4_build._stock_car(
            fh4_cars,
            ns,
            db,
            strings,
            fh4_db_path,
            {"media": media},
            skip_split_tyres=False,
            players_only=True,
        )
    if spec_dict is None:
        raise ValueError(f"{media}: not a playable FH4 car")
    return fh4_build.Spec(**spec_dict)


def _pack_fh4_dsfcar(
    spec: Any,
    *,
    key: str,
    version: int,
    resolved_builder: str | None,
    car_model_id: int,
    car_sp: bytes,
    parsed_sp: _ParsedCarSp,
    group: str,
    images: dict[str, bytes],
    bars: dict[str, Any],
    report: dict[str, Any],
    unpack_only: bool,
) -> tuple[dict[str, Any], bytes | None, int, dict[str, bytes] | None]:
    from dsfforza.build import dsfcar

    requires = [
        *dsfcar.PIPELINE_REQUIRES,
        "hud.multi_emblem",
        *_shader_requirements_from_parsed(car_sp, parsed_sp),
    ]
    source_info: dict[str, Any] = {
        "pipeline": "dsfforza",
        "game": "FH4",
        "media": spec.media,
        "plate_source": "text",
    }
    if resolved_builder:
        source_info["builder"] = resolved_builder

    manifest: dict[str, Any] = {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": key,
        "version": version,
        "car": {
            "file": dsfcar.CAR,
            "sha256": parsed_sp.sha256,
            "model_id": car_model_id,
            "host": spec.host,
        },
        "names": {
            "display": spec.display,
            "make": spec.make,
            "model": spec.model,
            "year": spec.year,
            "maker_group": group,
        },
        "images": {k: v for k, v in dsfcar.IMAGE_MEMBERS.items() if v in images},
        "requires": requires,
        "source": source_info,
    }
    garage = dsfcar._garage_manifest_fields({"handling": {"bars": bars}, "vehicle_stats": report.get("vehicle_stats")})
    if garage:
        manifest["garage"] = garage

    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    members: dict[str, bytes] = {dsfcar.MANIFEST: manifest_bytes, dsfcar.CAR: car_sp}
    for name in sorted(images):
        members[name] = images[name]

    problems = _validate_car_members(manifest, car_sp, members, parsed=parsed_sp)
    if problems:
        raise ValueError(f"packed .dsfcar failed validation: {'; '.join(problems)}")

    if unpack_only:
        return manifest, None, sum(len(v) for v in members.values()), members

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            comp = zipfile.ZIP_DEFLATED if name == dsfcar.EMBLEM else zipfile.ZIP_STORED
            z.writestr(name, data, compress_type=comp)
    dsfcar_bytes = buf.getvalue()
    return manifest, dsfcar_bytes, len(dsfcar_bytes), None


def _build_fh4_car(
    job_dict: dict[str, Any],
    *,
    media: str,
    key: str,
    game_dir: Path,
    cache_dir: Path,
    resolved_builder: str | None,
    version: int,
    render_picture: bool,
    render_preview_png: bool,
    unpack_only: bool,
    compression: str,
    started: float,
) -> dict[str, Any]:
    """Convert one FH4 car inside Pyodide/CPython and return the standard `build_car` result dict."""
    from dsfforza.build import car_manager, port_car
    from dsfforza.build import fh4 as fh4_build

    source = job_dict.get("source") if isinstance(job_dict.get("source"), dict) else {}
    raw_cars = job_dict.get("fh4_cars") or source.get("cars")
    raw_db = job_dict.get("fh4_db") or source.get("db")
    if job_dict.get("fh4_reader"):
        os.environ["DSFF_FH4_READER"] = str(job_dict["fh4_reader"])
    elif os.environ.get("DSFF_FH4_READER") and not Path(os.environ["DSFF_FH4_READER"]).is_file():
        os.environ.pop("DSFF_FH4_READER", None)
    if not raw_cars or not raw_db:
        return _fh4_error_result(
            key,
            media,
            started,
            "Missing FH4 media/cars directory or decrypted FH4 SQLite database",
        )

    fh4_cars = Path(raw_cars)
    fh4_db_path = Path(raw_db)
    succeeded = False
    tmp_ctx = (
        contextlib.nullcontext(Path(job_dict["work_dir"]))
        if job_dict.get("work_dir")
        else tempfile.TemporaryDirectory(prefix=f"dsff-web-fh4-{media}-")
    )
    log_buf = io.StringIO()

    with tmp_ctx as tmp_dir, _with_out_paths(cache_dir):
        run_dir = Path(tmp_dir) / "fh4_run"
        try:
            spec = _resolve_fh4_spec(fh4_cars, fh4_db_path, media)
            old_out, old_err = sys.stdout, sys.stderr
            sys.stdout = sys.stderr = log_buf
            try:
                chunk_path, used_dsf, bars = fh4_build.run(
                    fh4_cars,
                    run_dir,
                    spec,
                    fh4_db_path,
                    previews=False,
                    merged_archive=False,
                )
            finally:
                sys.stdout, sys.stderr = old_out, old_err

            report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
            car_model_id, car_sp, parsed_sp = _build_and_compress_car_sp(
                chunk_path,
                spec.host,
                used_dsf,
                compression,
                vsct_override=port_car.vsct_spec_from_dict(report.get("vsct")),
            )
            group, images, preview_png = _render_fh4_car_images(
                spec,
                used_dsf,
                chunk_path,
                game_dir,
                fh4_cars,
                fh4_db_path,
                render_picture=render_picture,
                render_preview_png=render_preview_png,
            )
            manifest, dsfcar_bytes, dsfcar_size, out_members = _pack_fh4_dsfcar(
                spec,
                key=key,
                version=version,
                resolved_builder=resolved_builder,
                car_model_id=car_model_id,
                car_sp=car_sp,
                parsed_sp=parsed_sp,
                group=group,
                images=images,
                bars=bars,
                report=report,
                unpack_only=unpack_only,
            )

            if job_dict.get("check_plugin"):
                plugin = game_dir / car_manager.PLUGIN
                if plugin.is_file():
                    car_manager.check_plugin(plugin, manifest["requires"], manifest["key"])

            uids_b64, sound_ids_b64 = _encode_car_id_caches(parsed_sp)
            succeeded = True
            return {
                "ok": True,
                "key": manifest["key"],
                "media": media,
                "game": "FH4",
                "display": manifest["names"]["display"],
                "builder": resolved_builder,
                "dsfcar_bytes": dsfcar_bytes,
                "dsfcar_size": dsfcar_size,
                "members": out_members,
                "picture_png_bytes": preview_png,
                "manifest": manifest,
                "car_uids_b64": uids_b64,
                "car_sound_ids_b64": sound_ids_b64,
                "report": report,
                "seconds": round(time.time() - started, 1),
                "error": None,
                "log": log_buf.getvalue()[-4000:],
            }
        except BaseException as error:  # noqa: BLE001 - returned cleanly to JS worker caller
            return _fh4_error_result(
                key,
                media,
                started,
                f"{type(error).__name__}: {error}",
                tb=traceback.format_exc()[-4000:],
                log=log_buf.getvalue()[-4000:],
            )
        finally:
            fh4_build._release_car()
            _BUILD_CAR_GC_STATE[0] += 1
            if not succeeded or (_BUILD_CAR_GC_STATE[0] % _BUILD_CAR_GC_INTERVAL == 0):
                gc.collect()


def _encode_car_id_caches(parsed_sp: _ParsedCarSp) -> tuple[str | None, str | None]:
    from dsfforza.build import car_manager

    s = parsed_sp.summary
    uids_b64 = car_manager._encode_uids(s.defined_uids) if s.defined_uids is not None else None
    sound_ids_b64 = car_manager._encode_sound_ids(s.sound_ids) if s.sound_ids is not None else None
    return uids_b64, sound_ids_b64


def build_car(job_dict: dict[str, Any]) -> dict[str, Any]:
    """Convert one car, render its garage picture & glyphs, and assemble a valid `.dsfcar`.

    When `job_dict["unpack_only"]` is true, skips ZIP packing and returns the validated member
    bytes dict in `"members"` (with `"dsfcar_bytes": None` and `"dsfcar_size"` set to the sum of
    member sizes) for direct writable-folder installation without pack -> unpack overhead.
    When `job_dict["render_preview_png"]` is false, skips redundant Pillow PNG encoding of the
    garage picture when `picture.dds` is already produced.
    """
    from dsfforza.build import builder_version, car_compression, dsfcar, port_batch

    started = time.time()
    media, game = str(job_dict["media"]), str(job_dict["game"])
    key = dsfcar.key_of(game, media)
    game_dir, cache_dir = Path(job_dict["game_dir"]), Path(job_dict["cache"])
    dsf = Path(job_dict.get("dsf") or (game_dir / "Install" / "dngvehicles.sp"))
    isos = [Path(p) for p in job_dict.get("isos", [])]
    dlc_paths = [Path(p) for p in job_dict.get("dlc_files", [])]
    port_options = list(job_dict.get("port_options") or shlex.split(port_batch.DEFAULT_PORT_OPTIONS, posix=True))
    spool_id, version = int(job_dict.get("spool_id", 1)), int(job_dict.get("version", 1))
    render_picture = bool(job_dict.get("render_picture", True))
    render_preview_png = bool(job_dict.get("render_preview_png", True))
    unpack_only = bool(job_dict.get("unpack_only", False))
    compression = car_compression.normalize_mode(job_dict.get("car_compression"))

    configure_runtime(game_dir, cache_dir)
    resolved_builder = job_dict.get("builder") or builder_version.read()

    if game.upper() == "FH4":
        return _build_fh4_car(
            job_dict,
            media=media,
            key=key,
            game_dir=game_dir,
            cache_dir=cache_dir,
            resolved_builder=resolved_builder,
            version=version,
            render_picture=render_picture,
            render_preview_png=render_preview_png,
            unpack_only=unpack_only,
            compression=compression,
            started=started,
        )

    succeeded = False

    classified_isos, packages, _, _, _ = classify_forza_files([*isos, *dlc_paths])
    if classified_isos:
        isos = classified_isos

    tmp_ctx = (
        contextlib.nullcontext(Path(job_dict["work_dir"]))
        if job_dict.get("work_dir")
        else tempfile.TemporaryDirectory(prefix=f"dsff-web-{media}-")
    )
    log_buf = io.StringIO()

    with tmp_ctx as tmp_dir, _with_out_paths(cache_dir), _with_dlc_packages(packages):
        work_dir = Path(tmp_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        chunk_path = work_dir / f"{media}.chnk"
        report_path = work_dir / f"{media}.json"
        worker_job = {
            "builder": resolved_builder,
            "media": media,
            "game": game,
            "year": job_dict.get("year"),
            "games": job_dict.get("games") or game,
            "source": job_dict["source"],
            "spool_id": spool_id,
            "dsf": str(dsf),
            "game_dir": str(game_dir),
            "cache": str(cache_dir),
            "isos": [str(p) for p in isos],
            "port_options": port_options,
            "chunk": str(chunk_path),
            "report": str(report_path),
        }
        try:
            report, fallback = _run_worker_with_fallbacks(worker_job, work_dir, log_buf)
            if not report.get("ok") or not chunk_path.is_file():
                return {
                    "ok": False,
                    "key": key,
                    "media": media,
                    "game": game,
                    "dsfcar_bytes": None,
                    "dsfcar_size": 0,
                    "members": None,
                    "picture_png_bytes": None,
                    "manifest": None,
                    "report": report,
                    "seconds": round(time.time() - started, 1),
                    "error": report.get("error") or "conversion failed",
                    "log": log_buf.getvalue()[-4000:],
                }

            entry = report["entry"]
            if fallback:
                entry["batch_fallback"] = fallback
            car_model_id, car_sp, parsed_sp = _build_and_compress_car_sp(chunk_path, entry["host"], dsf, compression)
            t, group, images, preview_png = _render_car_images(
                entry,
                dsf,
                chunk_path,
                game_dir,
                isos,
                render_picture=render_picture,
                render_preview_png=render_preview_png,
                cache_dir=cache_dir,
            )
            if unpack_only:
                manifest, members = _assemble_car_package(
                    entry,
                    t,
                    group,
                    car_sp,
                    images,
                    version=version,
                    builder=resolved_builder,
                    model_id=car_model_id,
                    parsed=parsed_sp,
                )
                dsfcar_bytes, dsfcar_size = None, sum(len(v) for v in members.values())
            else:
                manifest, dsfcar_bytes = _pack_single_dsfcar(
                    entry,
                    t,
                    group,
                    car_sp,
                    images,
                    None,
                    version=version,
                    builder=resolved_builder,
                    model_id=car_model_id,
                    parsed=parsed_sp,
                )
                members, dsfcar_size = None, len(dsfcar_bytes)

            if job_dict.get("check_plugin"):
                from dsfforza.build import car_manager

                plugin = game_dir / car_manager.PLUGIN
                if plugin.is_file():
                    car_manager.check_plugin(plugin, manifest["requires"], manifest["key"])
            uids_b64, sound_ids_b64 = _encode_car_id_caches(parsed_sp)
            succeeded = True
            return {
                "ok": True,
                "key": manifest["key"],
                "media": media,
                "game": game,
                "display": manifest["names"]["display"],
                "builder": resolved_builder,
                "dsfcar_bytes": dsfcar_bytes,
                "dsfcar_size": dsfcar_size,
                "members": members,
                "picture_png_bytes": preview_png,
                "manifest": manifest,
                "car_uids_b64": uids_b64,
                "car_sound_ids_b64": sound_ids_b64,
                "report": report,
                "seconds": round(time.time() - started, 1),
                "error": None,
                "log": log_buf.getvalue()[-4000:],
            }
        except BaseException as error:  # noqa: BLE001 - returned cleanly to JS worker caller
            return {
                "ok": False,
                "key": key,
                "media": media,
                "game": game,
                "dsfcar_bytes": None,
                "dsfcar_size": 0,
                "members": None,
                "picture_png_bytes": None,
                "manifest": None,
                "report": None,
                "seconds": round(time.time() - started, 1),
                "error": f"{type(error).__name__}: {error}",
                "traceback": traceback.format_exc()[-4000:],
                "log": log_buf.getvalue()[-4000:],
            }
        finally:
            port_batch._clear_car_caches()
            _BUILD_CAR_GC_STATE[0] += 1
            if not succeeded or (_BUILD_CAR_GC_STATE[0] % _BUILD_CAR_GC_INTERVAL == 0):
                gc.collect()


# --- 4. apply_manager -----------------------------------------------------------------------

_LIGHTWEIGHT_CAR_FILES = ("car.json", "picture.dds", "badge.png", "plate.png", "emblem.dds")
# Emscripten WORKERFS emblem cache: (path, size, mtime_ns) -> interned valid emblem bytes or None.
_EMBLEM_CACHE: dict[tuple[str, int, int], bytes | None] = {}


def _link_or_copy(src: Path, dst: Path) -> None:
    """Symlink `dst -> src` (zero-copy across WORKERFS -> MEMFS), falling back to file copy."""
    try:
        dst.symlink_to(src.resolve())
    except OSError:
        shutil.copyfile(src, dst)


def _staging_stub_files(game_dir: Path) -> set[str]:
    """Car files seeded as 0-byte regular files inside `stage_dir`.

    `car_gui._rel_to_game()` calls `path.resolve().relative_to(stage_dir.resolve())`, so files
    referenced by runtime lists (`pictures.txt`, `glyphs.txt`) must be regular files inside
    `stage_dir` rather than symlinks pointing back to `game_dir`. `emblem.dds` is always
    stubbed here and read from `game_dir` via `_with_staged_emblems()` so 700+ cars never copy
    ~95 MB of identical emblems into MEMFS.
    """
    from dsfforza.build import car_gui, car_manager, dsfcar

    caps = car_manager.plugin_capabilities(game_dir / car_manager.PLUGIN) or set()
    stubs = {dsfcar.EMBLEM}
    if car_gui.CAP_GUI_PICTURES in caps:
        stubs.add(dsfcar.PICTURE)
    if car_gui.CAP_HUD_FONTS in caps:
        stubs.update((dsfcar.BADGE, dsfcar.PLATE))
    return stubs


def _seed_car_folder(src_car: Path, dst_car: Path, *, stub_files: set[str]) -> bool:
    """Populate one car folder in `stage_dir` without copying unneeded image bytes."""
    from dsfforza.build import dsfcar

    dst_car.mkdir(parents=True, exist_ok=True)
    seeded_emblem = False
    for name in _LIGHTWEIGHT_CAR_FILES:
        src_f = src_car / name
        if not src_f.is_file():
            continue
        dst_f = dst_car / name
        if name in stub_files:
            dst_f.write_bytes(b"")
            if name == dsfcar.EMBLEM:
                seeded_emblem = True
        else:
            _link_or_copy(src_f, dst_f)
    return seeded_emblem


def _seed_staging(game_dir: Path, stage_dir: Path) -> set[str]:
    """Seed lightweight manager state, car metadata/stubs, traffic, and plugin into `stage_dir`.

    Returns the set of car keys whose `emblem.dds` was seeded as a 0-byte stub (real bytes live
    in `game_dir` and are read on demand by `_with_staged_emblems()`).
    """
    from dsfforza.build import car_manager, traffic

    stage_dir.mkdir(parents=True, exist_ok=True)
    stub_files = _staging_stub_files(game_dir)
    seeded_emblem_keys: set[str] = set()
    src_cars = game_dir / car_manager.CARS_DIR
    dst_cars = stage_dir / car_manager.CARS_DIR
    if src_cars.is_dir():
        dst_cars.mkdir(parents=True, exist_ok=True)
        state_file = src_cars / car_manager.STATE
        dst_state = dst_cars / car_manager.STATE
        if state_file.is_file() and not dst_state.exists():
            shutil.copyfile(state_file, dst_state)
        for child in sorted(src_cars.iterdir()):
            if not child.is_dir():
                continue
            target_car = dst_cars / child.name
            if target_car.exists():
                continue
            if _seed_car_folder(child, target_car, stub_files=stub_files):
                seeded_emblem_keys.add(child.name)

    src_traffic = game_dir / "dsfcars" / "traffic"
    if src_traffic.is_dir():
        shutil.copytree(src_traffic, stage_dir / "dsfcars" / "traffic", dirs_exist_ok=True)

    plugin_src = game_dir / car_manager.PLUGIN
    if plugin_src.is_file():
        plugin_dst = stage_dir / car_manager.PLUGIN
        plugin_dst.parent.mkdir(parents=True, exist_ok=True)
        _link_or_copy(plugin_src, plugin_dst)

    ini_src = game_dir / traffic.PLUGIN_INI
    if ini_src.is_file():
        ini_dst = stage_dir / traffic.PLUGIN_INI
        ini_dst.parent.mkdir(parents=True, exist_ok=True)
        _link_or_copy(ini_src, ini_dst)

    return seeded_emblem_keys


def _read_valid_emblem(path: Path, intern: dict[bytes, bytes], *, use_cache: bool) -> bytes | None:
    """Read and validate one `emblem.dds`, interning identical bytes to keep RAM & compares O(1)."""
    from dsfforza.build import dsfcar

    cache_key: tuple[str, int, int] | None = None
    if use_cache:
        try:
            st = path.stat()
        except OSError:
            return None
        cache_key = (str(path), st.st_size, st.st_mtime_ns)
        if cache_key in _EMBLEM_CACHE:
            cached = _EMBLEM_CACHE[cache_key]
            return intern.setdefault(cached, cached) if cached is not None else None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    valid = None if dsfcar.emblem_problems(data) else intern.setdefault(data, data)
    if cache_key is not None:
        _EMBLEM_CACHE[cache_key] = valid
    return valid


@contextlib.contextmanager
def _with_staged_emblems(
    game_dir: Path,
    seeded_emblem_keys: set[str],
    *,
    use_cache: bool | None = None,
):
    """Resolve 0-byte staged `emblem.dds` stubs back to `game_dir` without copying ~95 MB to MEMFS."""
    from dsfforza.build import car_gui, car_manager, dsfcar

    orig_emblems = car_gui.emblems
    cache_enabled = (sys.platform == "emscripten") if use_cache is None else use_cache

    def _staged_emblems(cars: list[dict]) -> dict[int, bytes]:
        out: dict[int, bytes] = {}
        intern: dict[bytes, bytes] = {}
        for car in cars:
            staged_path = Path(car["folder"]) / dsfcar.EMBLEM
            if not staged_path.is_file():
                continue
            key = str(car["key"])
            is_stub = key in seeded_emblem_keys and staged_path.stat().st_size == 0
            real_path = (game_dir / car_manager.CARS_DIR / key / dsfcar.EMBLEM) if is_stub else staged_path
            data = _read_valid_emblem(real_path, intern, use_cache=cache_enabled and is_stub)
            if data is not None:
                out[car["id"]] = data
        return out

    car_gui.emblems = _staged_emblems
    try:
        yield
    finally:
        car_gui.emblems = orig_emblems


def _resolve_unpacked_car_ids(
    manager: Any,
    key: str,
    folder: Path,
    manifest: dict[str, Any],
    *,
    uids_b64: str | None,
    sound_ids_b64: str | None,
    car_sp_sha256: str | None,
    stage_id: str | None = None,
) -> tuple[frozenset[bytes], frozenset[int], str, str]:
    """Independently verify unpacked `car.sp` (or an in-worker verified `CarSpSummary` bound
    to `manifest["car"]["sha256"]`) and return `(uids, sound_ids, uids_b64, sound_ids_b64)`.
    Caller-supplied `uids_b64` / `sound_ids_b64` are never trusted without verification."""
    from dsfforza.build import car_manager, dsfcar

    _ = uids_b64, sound_ids_b64, car_sp_sha256
    manifest_sha = manifest["car"]["sha256"]
    mid = manifest["car"].get("model_id") if dsfcar._is_int(manifest["car"].get("model_id")) else None
    host = manifest["car"].get("host") if dsfcar._is_int(manifest["car"].get("host")) else None

    car_sp_path: Path | None = None
    if stage_id:
        if stage_id in (".", "..") or "/" in stage_id or "\\" in stage_id:
            raise ValueError(f"{key}: invalid stage_id {stage_id!r}")
        candidates = [
            folder / dsfcar.CAR,
            manager.gui_base / "dsfcars" / ".staging" / stage_id / key / dsfcar.CAR,
        ]
    else:
        candidates = [
            folder / dsfcar.CAR,
            manager.gui_base / "dsfcars" / ".staging" / key / dsfcar.CAR,
            manager.gui_base / car_manager.CARS_DIR / key / dsfcar.CAR,
        ]
    for cand in candidates:
        if cand.is_file():
            car_sp_path = cand
            break

    def _from_verified_summary(car_sp_bytes: bytes, info: Any) -> tuple[frozenset[bytes], frozenset[int], str, str]:
        sp_problems = dsfcar.car_sp_problems(car_sp_bytes, mid, host, summary=info)
        sp_problems += dsfcar._shader_problems(
            car_sp_bytes, manifest.get("requires"), include_retired=False, summary=info
        )
        if sp_problems:
            raise ValueError(f"{key}: {'; '.join(sp_problems)}")
        car_uids = info.defined_uids if info.defined_uids is not None else frozenset()
        car_sounds = info.sound_ids if info.sound_ids is not None else frozenset()
        return car_uids, car_sounds, car_manager._encode_uids(car_uids), car_manager._encode_sound_ids(car_sounds)

    if car_sp_path is not None:
        car_sp = car_sp_path.read_bytes()
        actual_sha = dsfcar.sha256(car_sp)
        if actual_sha != manifest_sha:
            raise ValueError(f"{key}: {dsfcar.CAR}: SHA-256 differs from the manifest's")
        cached = _VERIFIED_CAR_SP_SUMMARIES.get(actual_sha)
        if (
            cached is not None
            and cached.car_sp_sha256 == actual_sha
            and cached.defined_uids is not None
            and cached.sound_ids is not None
        ):
            return _from_verified_summary(car_sp, cached)
        info = dsfcar.inspect_car_sp(car_sp, collect_uids=True, collect_sound_ids=True, car_sha256=actual_sha)
        return _from_verified_summary(car_sp, info)

    cached = _VERIFIED_CAR_SP_SUMMARIES.get(manifest_sha)
    if (
        cached is not None
        and cached.car_sp_sha256 == manifest_sha
        and cached.defined_uids is not None
        and cached.sound_ids is not None
    ):
        return _from_verified_summary(b"", cached)
    raise ValueError(f"{key}: missing {dsfcar.CAR} and no in-worker verified summary bound to manifest SHA-256")


def _install_unpacked_car(
    manager: Any,
    key: str,
    *,
    force: bool = False,
    uids_b64: str | None = None,
    sound_ids_b64: str | None = None,
    car_sp_sha256: str | None = None,
    stage_id: str | None = None,
) -> None:
    """Register a car whose files (`car.sp`, `car.json`, images) are already in `dsfcars/cars/<key>/`."""
    from dsfforza.build import car_manager, dsfcar

    folder = manager.cars_dir / key
    manifest_path = folder / dsfcar.MANIFEST
    if not manifest_path.is_file():
        raise ValueError(f"{key}: missing {dsfcar.MANIFEST} in {folder}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems = dsfcar.manifest_problems(manifest)
    if problems:
        raise ValueError(f"{key}: {'; '.join(problems)}")
    if manifest["key"] != key:
        raise ValueError(f"{key}: manifest key {manifest['key']!r} mismatch")

    car_uids, car_sounds, verified_uids_b64, verified_sounds_b64 = _resolve_unpacked_car_ids(
        manager,
        key,
        folder,
        manifest,
        uids_b64=uids_b64,
        sound_ids_b64=sound_ids_b64,
        car_sp_sha256=car_sp_sha256,
        stage_id=stage_id,
    )

    manager.require_plugin(manifest["requires"], key)
    clash = manager.key_clash(key)
    if clash:
        raise SystemExit(f"{key}: {clash} differs only in case and would share its files; not installed")
    old = manager.state["cars"].get(key)
    if old and old["version"] > manifest["version"] and not force:
        raise SystemExit(f"{key}: version {old['version']} is installed, the package is {manifest['version']}")
    manager._check_uid_clashes(key, car_uids)
    manager._check_sound_clashes(key, car_sounds)
    new_key = key not in manager.state["ids"]
    model_id = manager.allocate(key)
    if model_id in car_manager.archive_ids(manager.archive):
        if new_key:
            del manager.state["ids"][key]
        raise SystemExit(f"{key}: ID {model_id} is in {manager.archive}; not installed")

    car_sha = manifest["car"]["sha256"]
    manager.state["cars"][key] = {
        "id": model_id,
        "version": manifest["version"],
        "enabled": old["enabled"] if old else True,
        "sha256": car_sha,
    }
    manager.state.setdefault("uids", {})[key] = {"sha256": car_sha, "data": verified_uids_b64}
    manager._set_cached_uids(key, car_sha, car_uids)
    manager.state.setdefault("sound_ids", {})[key] = {"sha256": car_sha, "data": verified_sounds_b64}
    manager._set_cached_sound_ids(key, car_sha, car_sounds)
    manager._manifests[key] = manifest
    manager.save()
    manager.log(f"{key}: registered as ID {model_id} ({manifest['names']['display']})")


def _collect_compat_emblem_ops(stage_dir: Path, game_dir: Path | None) -> tuple[list[str], list[str]]:
    """Collect writes and stale deletions for legacy `emblem_compat_*.dds` files."""
    from dsfforza.build import car_gui, car_manager

    cars_root = stage_dir / car_manager.CARS_DIR
    written = (
        [f.relative_to(stage_dir).as_posix() for f in sorted(cars_root.glob(car_gui.EMBLEM_COMPAT_GLOB)) if f.is_file()]
        if cars_root.is_dir()
        else []
    )
    if game_dir is None:
        return written, []
    src_cars = game_dir / car_manager.CARS_DIR
    if not src_cars.is_dir():
        return written, []
    written_set = set(written)
    deleted = [
        (car_manager.CARS_DIR / f.name).as_posix()
        for f in sorted(src_cars.glob(car_gui.EMBLEM_COMPAT_GLOB))
        if (car_manager.CARS_DIR / f.name).as_posix() not in written_set
    ]
    return written, deleted


def _collect_traffic_ops(stage_dir: Path, game_dir: Path | None) -> tuple[list[str], list[str]]:
    """Collect writes and stale deletions for `dsfcars/traffic/*` files."""
    traffic_rel = Path("dsfcars") / "traffic"
    stage_traffic = stage_dir / traffic_rel
    written = (
        [f.relative_to(stage_dir).as_posix() for f in sorted(stage_traffic.rglob("*")) if f.is_file()]
        if stage_traffic.is_dir()
        else []
    )
    if game_dir is None:
        return written, []
    src_traffic = game_dir / traffic_rel
    if not src_traffic.is_dir():
        return written, []
    written_set = set(written)
    deleted = [
        f.relative_to(game_dir).as_posix()
        for f in sorted(src_traffic.rglob("*"))
        if f.is_file() and f.relative_to(game_dir).as_posix() not in written_set
    ]
    return written, deleted


def _collect_staged_writes(
    stage_dir: Path,
    installed_full_keys: set[str],
    removed_keys: set[str],
    game_dir: Path | None = None,
) -> tuple[list[str], list[str]]:
    """List relative paths in `stage_dir` to write to the game folder, and paths to delete."""
    from dsfforza.build import car_gui, car_manager, traffic

    writes: list[str] = []
    deletes: list[str] = [f"dsfcars/cars/{k}" for k in sorted(removed_keys)]

    always_files = [
        car_manager.CARS_DIR / car_manager.STATE,
        car_manager.CARS_DIR / car_manager.LIST,
        car_manager.LUA,
        car_gui.HUD_LUA,
        car_gui.PICTURES_LIST,
        car_gui.STRINGS_LIST,
        car_gui.GLYPHS_LIST,
        traffic.TRAFFIC_LUA,
    ]
    writes.extend(rel.as_posix() for rel in always_files if (stage_dir / rel).is_file())

    compat_writes, compat_deletes = _collect_compat_emblem_ops(stage_dir, game_dir)
    writes.extend(compat_writes)
    deletes.extend(compat_deletes)

    for key in sorted(installed_full_keys):
        car_folder = stage_dir / car_manager.CARS_DIR / key
        if car_folder.is_dir():
            writes.extend(f.relative_to(stage_dir).as_posix() for f in sorted(car_folder.rglob("*")) if f.is_file())

    generated_root = stage_dir / car_gui.GENERATED
    generated_writes = (
        [f.relative_to(stage_dir).as_posix() for f in sorted(generated_root.rglob("*")) if f.is_file()]
        if generated_root.is_dir()
        else []
    )
    writes.extend(generated_writes)

    traffic_writes, traffic_deletes = _collect_traffic_ops(stage_dir, game_dir)
    writes.extend(traffic_writes)
    deletes.extend(traffic_deletes)

    if not generated_writes:
        deletes.append(car_gui.GENERATED.as_posix())
    for optional_file in (car_gui.HUD_LUA, car_gui.PICTURES_LIST, car_gui.STRINGS_LIST, car_gui.GLYPHS_LIST):
        if not (stage_dir / optional_file).is_file():
            deletes.append(optional_file.as_posix())

    return sorted(dict.fromkeys(writes)), sorted(dict.fromkeys(deletes))


def _install_package_fast(
    manager: Any,
    pkg_path: Path,
    *,
    force: bool = False,
    uids_b64: str | None = None,
    sound_ids_b64: str | None = None,
    car_sp_sha256: str | None = None,
) -> str:
    """Install a `.dsfcar` package through full `dsfcar.read_for_install` validation,
    reusing a `car_sp_sha256`-bound `CarSpSummary` only when cached from this worker."""
    _ = uids_b64, sound_ids_b64
    summary = (
        _VERIFIED_CAR_SP_SUMMARIES.get(car_sp_sha256) if isinstance(car_sp_sha256, str) and car_sp_sha256 else None
    )
    return manager.install(pkg_path, force=force, summary=summary)


def _execute_manager_actions(
    manager: Any,
    actions: list[dict[str, Any]],
    pkg_dir: Path | None,
    installed_full_keys: set[str],
    removed_keys: set[str],
    seeded_emblem_keys: set[str] | None = None,
) -> None:
    """Execute a list of manager actions inside `manager.batch()`."""
    for item in actions:
        kind = str(item.get("type") or item.get("action") or "").lower()
        force = bool(item.get("force", False))
        if kind == "install":
            raw_pkg = item.get("package") or item.get("path")
            if not raw_pkg:
                raise ValueError("install action requires 'package'")
            pkg_path = Path(raw_pkg)
            if not pkg_path.is_absolute() and pkg_dir is not None:
                pkg_path = pkg_dir / pkg_path
            key = _install_package_fast(
                manager,
                pkg_path,
                force=force,
                uids_b64=item.get("uids_b64"),
                sound_ids_b64=item.get("sound_ids_b64"),
                car_sp_sha256=item.get("car_sp_sha256"),
            )
            installed_full_keys.add(key)
            removed_keys.discard(key)
            if seeded_emblem_keys is not None:
                seeded_emblem_keys.discard(key)
        elif kind == "install_unpacked":
            key = str(item["key"])
            _install_unpacked_car(
                manager,
                key,
                force=force,
                uids_b64=item.get("uids_b64"),
                sound_ids_b64=item.get("sound_ids_b64"),
                car_sp_sha256=item.get("car_sp_sha256"),
                stage_id=item.get("stage_id"),
            )
            removed_keys.discard(key)
            if seeded_emblem_keys is not None:
                seeded_emblem_keys.discard(key)
        elif kind == "enable":
            manager.set_enabled(str(item["key"]), enabled=True)
        elif kind == "disable":
            manager.set_enabled(str(item["key"]), enabled=False)
        elif kind == "remove":
            key = str(item["key"])
            manager.remove(key)
            removed_keys.add(key)
            installed_full_keys.discard(key)
            if seeded_emblem_keys is not None:
                seeded_emblem_keys.discard(key)
        else:
            raise ValueError(f"unknown manager action: {kind!r}")


def apply_manager(
    game_dir: str | Path,
    actions: list[dict[str, Any]],
    packages_dir: str | Path | None = None,
    *,
    out_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    allow_missing_plugin: bool = False,
) -> dict[str, Any]:
    """Run `car_manager.Manager` for installs/enable/disable/remove and regenerate `dsfcars/generated/`.

    When `out_dir` is provided, `game_dir` is treated as read-only (as under WORKERFS in a
    Web Worker) and all outputs are written to `out_dir`, returning the list of relative
    file paths to write (`writes`) and delete (`deletes`).
    """
    from dsfforza.build import car_manager

    game = Path(game_dir)
    pkg_dir = Path(packages_dir) if packages_dir is not None else None
    configure_runtime(game, cache_dir)
    logs: list[str] = []
    warnings: list[str] = []

    legacy = [p.as_posix() for p in car_manager.old_layout(game)]
    if legacy:
        return {
            "ok": False,
            "error": (
                f"Legacy dsfforza/ layout detected ({', '.join(legacy)}). "
                "Migrate with tools/install.ps1 -Migrate first."
            ),
            "status": None,
            "writes": [],
            "deletes": [],
            "logs": logs,
            "warnings": warnings,
        }

    staged = out_dir is not None
    target_dir = Path(out_dir) if staged else game
    seeded_emblem_keys = _seed_staging(game, target_dir) if staged else set()

    out_ctx = _with_out_paths(cache_dir) if cache_dir is not None else contextlib.nullcontext()
    emblem_ctx = _with_staged_emblems(game, seeded_emblem_keys) if staged else contextlib.nullcontext()
    installed_full_keys: set[str] = set()
    removed_keys: set[str] = set()

    with out_ctx, emblem_ctx:
        manager = car_manager.Manager(
            target_dir,
            archive=game / car_manager.ARCHIVE,
            log=logs.append,
            gui_base=game,
        )
        if allow_missing_plugin and not (target_dir / car_manager.PLUGIN).is_file():
            warnings.append("plugins/dsfcars.asi is not installed yet; install it before launching the game.")
            manager.require_plugin = lambda _req, _what: None  # type: ignore[method-assign]

        try:
            if manager.has_gui_files():
                manager.require_gui_data()
            with manager.batch():
                _execute_manager_actions(
                    manager, actions, pkg_dir, installed_full_keys, removed_keys, seeded_emblem_keys
                )
        except (SystemExit, ValueError, OSError) as error:
            return {
                "ok": False,
                "error": str(error),
                "status": manager.status_data(),
                "writes": [],
                "deletes": [],
                "logs": logs,
                "warnings": warnings,
                "staging_dir": str(target_dir) if staged else None,
            }

    writes, deletes = (
        _collect_staged_writes(target_dir, installed_full_keys, removed_keys, game) if staged else ([], [])
    )
    return {
        "ok": True,
        "error": None,
        "status": manager.status_data(),
        "writes": writes,
        "deletes": deletes,
        "logs": logs,
        "warnings": warnings,
        "staging_dir": str(target_dir) if staged else None,
    }
