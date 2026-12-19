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
import zipfile
from pathlib import Path
from typing import Any

# Ensure `/repo/src` is on `sys.path` inside Pyodide (no-op if already installed in CPython).
_REPO_SRC = Path("/repo/src")
if _REPO_SRC.is_dir() and str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))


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
        os.environ["DSFFORZA_GLASS_DONOR_CACHE"] = str(Path(cache_dir) / "glass-donors")
    if sys.platform == "emscripten":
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
    saved = (
        host_select.DEFAULT_LUA,
        host_select.SURVEY_CACHE,
        host_select.DOORS_MEMO,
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
    try:
        yield out_root, cache
    finally:
        (
            host_select.DEFAULT_LUA,
            host_select.SURVEY_CACHE,
            host_select.DOORS_MEMO,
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


def _path_stamp(path: Path) -> tuple[str, int, int] | None:
    """Cache stamp `(path, size, mtime_ns)` for a file, or None when absent."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_size, st.st_mtime_ns)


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
        self.emblem_key: Any = None
        self.emblem: bytes | None = None
        self.backdrop_key: Any = None
        self.backdrop: Any = None
        self.codes_key: Any = None
        self.codes: tuple[dict[str, Any], dict[Any, Any]] | None = None
        self.fonts_key: Any = None
        self.fonts: tuple[Any, dict[Any, Any]] | None = None
        self.texts_key: Any = None
        self.texts: dict[tuple[str, str], dict[str, Any]] = {}

    def clear(self) -> None:
        if self.ui is not None:
            with contextlib.suppress(Exception):  # noqa: BLE001
                self.ui.close()
        self.template_key = None
        self.template = None
        self.ui_key = None
        self.ui = None
        self.logos.clear()
        self.emblem_key = None
        self.emblem = None
        self.backdrop_key = None
        self.backdrop = None
        self.codes_key = None
        self.codes = None
        self.fonts_key = None
        self.fonts = None
        self.texts_key = None
        self.texts.clear()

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
        from dsfforza.build import fm4_dlc
        from dsfforza.game import gui_assets

        pkgs = fm4_dlc.packages()
        key = (
            tuple(_path_stamp(p) for p in isos),
            tuple(_path_stamp(Path(getattr(p, "path", p))) for p in pkgs),
        )
        if self.ui is None or self.ui_key != key:
            if self.ui is not None:
                with contextlib.suppress(Exception):  # noqa: BLE001
                    self.ui.close()
            self.ui = gui_assets.ForzaUI.of(isos)
            self.ui_key = key
            self.logos.clear()
            self.emblem_key = None
            self.emblem = None
        return self.ui, key

    def get_logo(self, ui: Any, name: str) -> Any:
        from dsfforza.game import gui_assets

        if name not in self.logos:
            self.logos[name] = gui_assets.logo_image(ui, name)
        return self.logos[name]

    def get_emblem(self, ui: Any, ui_key: Any, template: bytes | None, gui_key: Any) -> bytes:
        from dsfforza.game import gui_assets

        key = (ui_key, gui_key)
        if self.emblem is None or self.emblem_key != key:
            self.emblem, _ = gui_assets.emblem_dds(ui, template)
            self.emblem_key = key
        return self.emblem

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

    def get_vanilla_codes(self, locale_eng: Path) -> tuple[dict[str, Any], dict[Any, Any]]:
        from dsfforza.game import gui_assets

        key = (_path_stamp(locale_eng), _path_stamp(gui_assets.VEHICLE_STATS_LUA))
        if self.codes is None or self.codes_key != key:
            strings = gui_assets.read_strings(locale_eng) if locale_eng.is_file() else {}
            self.codes = gui_assets.vanilla_codes(strings)
            self.codes_key = key
        return self.codes

    def get_fonts(self, fonts_path: Path) -> tuple[Any, dict[Any, Any]]:
        from dsfforza.game import gui_assets

        key = _path_stamp(fonts_path)
        if self.fonts is None or self.fonts_key != key:
            self.fonts = gui_assets.glyph_images(fonts_path)
            self.fonts_key = key
        return self.fonts

    def get_car_text(self, entry: dict[str, Any], isos: list[Path], ui_key: Any) -> dict[str, Any]:
        from dsfforza.game import gui_assets

        if self.texts_key != ui_key:
            self.texts.clear()
            self.texts_key = ui_key
        tkey = (str(entry.get("game", "")), str(entry["media"]))
        if tkey not in self.texts:
            self.texts[tkey] = gui_assets.car_texts([entry], isos)[entry["media"]]
        return self.texts[tkey]


_RENDER_CACHE = _RenderAssetsCache()
_CLASSIFY_CACHE: dict[Any, tuple[list[Path], list[Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]] = {}


# --- Forza source classification & game data ------------------------------------------------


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
        if not path.is_file():
            notes.append(f"{path.name}: file not found; skipped")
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


def _build_roster_rows(
    roster_cars: dict[str, Any],
    isos: list[Path],
    installed_by_key: dict[str, dict[str, Any]],
    current_builder: str | None,
    cache_dir: Path | None = None,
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

    text_inputs = [{"media": c.name, "game": s.game} for c, s in chosen_list]
    texts = gui_assets.car_texts(text_inputs, isos) if text_inputs else {}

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


def discover(
    game_dir: str | Path,
    forza_files: list[str | Path],
    cache_dir: str | Path,
) -> dict[str, Any]:
    """Extract derived game data, scan Forza discs/DLC, and merge with installed manager state."""
    from dsfforza.build import builder_version, fm4_dlc, forza_roster

    _EMBLEM_CACHE.clear()
    _RENDER_CACHE.clear()
    _CLASSIFY_CACHE.clear()
    started = time.time()
    game = Path(game_dir)
    runtime = configure_runtime(game, cache_dir)
    isos, packages, discs_info, packs_info, notes = classify_forza_files(forza_files)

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
        current_builder = builder_version.read()
        rows = _build_roster_rows(roster_cars, isos, installed_by_key, current_builder, cache_dir=cache)

    return {
        "ok": True,
        "builder": current_builder,
        "runtime": runtime,
        "prepared": prepared,
        "discs": discs_info,
        "dlc_packs": packs_info,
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
            host_select.survey(dsf)
            timings["host_survey"] = round(time.time() - t0, 2)
            caches.append("host-survey.json")

            t0 = time.time()
            handling_dsf.load_fleet(dsf)
            timings["dsf_fleet"] = round(time.time() - t0, 2)
            caches.append("dsf-fleet.json")

            t0 = time.time()
            engine_sound.vanilla_index(dsf)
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
) -> tuple[dict[str, str | int | None], str, dict[str, bytes], bytes | None]:
    """Render badge, plate, emblem, and garage picture DDS (+ optional preview PNG) for one car."""
    from dsfforza.build import dsfcar
    from dsfforza.formats import xds
    from dsfforza.game import gui_assets

    gui_sp = game_dir / "Install" / "gui.sp"
    fonts_path = game_dir / "media" / "Fonts.fchunk"
    template = _RENDER_CACHE.get_template(gui_sp)
    ui, ui_key = _RENDER_CACHE.get_ui(isos)
    t = _RENDER_CACHE.get_car_text(entry, isos, ui_key)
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
    emblem_bytes = _RENDER_CACHE.get_emblem(ui, ui_key, template, _RENDER_CACHE.template_key)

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
        makes, models = _RENDER_CACHE.get_vanilla_codes(locale_eng)
        font_sheet, font_records = _RENDER_CACHE.get_fonts(fonts_path)

        pic_badge = (
            gui_assets.vanilla_glyph(font_sheet, font_records, makes[group][0], "badge") if group in makes else None
        )
        if pic_badge is None:
            pic_badge = badge_img
        exact = models.get((group, t["model"]))
        pic_plate = gui_assets.vanilla_glyph(font_sheet, font_records, exact[0], "plate") if exact else None
        if pic_plate is None:
            pic_plate = plate_img

        rendered = gui_assets.render_car((dsf, chunk_path), entry["spool_id"])
        picture = gui_assets.compose_picture(rendered, pic_badge, pic_plate, backdrop)
        images[dsfcar.PICTURE] = gui_assets.picture_dds(picture, template)
        if render_preview_png:
            preview_png = xds.png_bytes(picture.w, picture.h, gui_assets.preview_rgba(picture))

    return t, group, images, preview_png


def _validate_car_members(manifest: dict[str, Any], car_sp: bytes, members: dict[str, bytes]) -> list[str]:
    """Validate finalized manifest and in-memory package members with full `dsfcar.validate` parity."""
    from dsfforza.build import dsfcar

    out = [f"unexpected member {n!r}" for n in members if n not in dsfcar.MEMBERS]
    if dsfcar.MANIFEST not in members or dsfcar.CAR not in members:
        return [*out, f"{dsfcar.MANIFEST} and {dsfcar.CAR} are required"]
    out += dsfcar.manifest_problems(manifest)
    car = manifest.get("car")
    if isinstance(car, dict):
        mid = car.get("model_id") if dsfcar._is_int(car.get("model_id")) else None
        host = car.get("host") if dsfcar._is_int(car.get("host")) else None
        out += dsfcar.car_sp_problems(car_sp, mid, host)
    out += dsfcar._shader_problems(car_sp, manifest.get("requires"), include_retired=not isinstance(car, dict))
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
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build, finalize, validate, and return `(manifest, members)` without ZIP packing."""
    from dsfforza.build import dsfcar

    requires = list(dsfcar.PIPELINE_REQUIRES)
    requires.extend(dsfcar.shader_requirements(car_sp))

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
            "sha256": dsfcar.sha256(car_sp),
            "model_id": entry["spool_id"],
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

    # Deep-copy through JSON round-trip identically to dsfcar.write() so serialized car.json matches byte-for-byte.
    final_manifest = json.loads(json.dumps(manifest))
    manifest_bytes = (json.dumps(final_manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    members: dict[str, bytes] = {
        dsfcar.MANIFEST: manifest_bytes,
        dsfcar.CAR: car_sp,
    }
    for name in sorted(images):
        members[name] = images[name]

    problems = _validate_car_members(final_manifest, car_sp, members)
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
) -> tuple[dict[str, Any], bytes]:
    """Assemble, validate, pack into a stored `.dsfcar` ZIP, and return `(manifest, dsfcar_bytes)`."""
    final_manifest, members = _assemble_car_package(
        entry,
        t,
        group,
        car_sp,
        images,
        version=version,
        builder=builder,
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    dsfcar_bytes = buf.getvalue()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(dsfcar_bytes)
    return final_manifest, dsfcar_bytes


def build_car(job_dict: dict[str, Any]) -> dict[str, Any]:
    """Convert one car, render its garage picture & glyphs, and assemble a valid `.dsfcar`.

    When `job_dict["unpack_only"]` is true, skips ZIP packing and returns the validated member
    bytes dict in `"members"` (with `"dsfcar_bytes": None` and `"dsfcar_size"` set to the sum of
    member sizes) for direct writable-folder installation without pack -> unpack overhead.
    When `job_dict["render_preview_png"]` is false, skips redundant Pillow PNG encoding of the
    garage picture when `picture.dds` is already produced.
    """
    from dsfforza.build import builder_version, car_package, dsfcar, port_batch

    started = time.time()
    media = str(job_dict["media"])
    game = str(job_dict["game"])
    key = dsfcar.key_of(game, media)
    game_dir = Path(job_dict["game_dir"])
    dsf = Path(job_dict.get("dsf") or (game_dir / "Install" / "dngvehicles.sp"))
    cache_dir = Path(job_dict["cache"])
    isos = [Path(p) for p in job_dict.get("isos", [])]
    dlc_paths = [Path(p) for p in job_dict.get("dlc_files", [])]
    port_options = list(job_dict.get("port_options") or shlex.split(port_batch.DEFAULT_PORT_OPTIONS, posix=True))
    spool_id = int(job_dict.get("spool_id", 1))
    version = int(job_dict.get("version", 1))
    render_picture = bool(job_dict.get("render_picture", True))
    render_preview_png = bool(job_dict.get("render_preview_png", True))
    unpack_only = bool(job_dict.get("unpack_only", False))

    configure_runtime(game_dir, cache_dir)
    classified_isos, packages, _, _, _ = classify_forza_files([*isos, *dlc_paths])
    if classified_isos:
        isos = classified_isos
    resolved_builder = job_dict.get("builder") or builder_version.read()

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
            _, car_sp = car_package.make_bytes(chunk_path, None, entry["host"], dsf)
            t, group, images, preview_png = _render_car_images(
                entry,
                dsf,
                chunk_path,
                game_dir,
                isos,
                render_picture=render_picture,
                render_preview_png=render_preview_png,
            )
            dsfcar_bytes: bytes | None = None
            members: dict[str, bytes] | None = None
            if unpack_only:
                manifest, members = _assemble_car_package(
                    entry,
                    t,
                    group,
                    car_sp,
                    images,
                    version=version,
                    builder=resolved_builder,
                )
                dsfcar_size = sum(len(v) for v in members.values())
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
                )
                dsfcar_size = len(dsfcar_bytes)

            if job_dict.get("check_plugin"):
                from dsfforza.build import car_manager

                plugin = game_dir / car_manager.PLUGIN
                if plugin.is_file():
                    car_manager.check_plugin(plugin, manifest["requires"], manifest["key"])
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
    from dsfforza.build import car_manager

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


def _install_unpacked_car(manager: Any, key: str, *, force: bool = False) -> None:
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

    manager.require_plugin(manifest["requires"], key)
    clash = manager.key_clash(key)
    if clash:
        raise SystemExit(f"{key}: {clash} differs only in case and would share its files; not installed")
    old = manager.state["cars"].get(key)
    if old and old["version"] > manifest["version"] and not force:
        raise SystemExit(f"{key}: version {old['version']} is installed, the package is {manifest['version']}")
    new_key = key not in manager.state["ids"]
    model_id = manager.allocate(key)
    if model_id in car_manager.archive_ids(manager.archive):
        if new_key:
            del manager.state["ids"][key]
        raise SystemExit(f"{key}: ID {model_id} is in {manager.archive}; not installed")

    manager.state["cars"][key] = {
        "id": model_id,
        "version": manifest["version"],
        "enabled": old["enabled"] if old else True,
        "sha256": manifest["car"]["sha256"],
    }
    manager._manifests[key] = manifest
    manager.save()
    manager.log(f"{key}: registered as ID {model_id} ({manifest['names']['display']})")


def _collect_staged_writes(
    stage_dir: Path,
    installed_full_keys: set[str],
    removed_keys: set[str],
) -> tuple[list[str], list[str]]:
    """List relative paths in `stage_dir` to write to the game folder, and paths to delete."""
    from dsfforza.build import car_gui, car_manager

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
    ]
    for rel in always_files:
        if (stage_dir / rel).is_file():
            writes.append(rel.as_posix())

    for key in sorted(installed_full_keys):
        car_folder = stage_dir / car_manager.CARS_DIR / key
        if car_folder.is_dir():
            for f in sorted(car_folder.rglob("*")):
                if f.is_file():
                    writes.append(f.relative_to(stage_dir).as_posix())

    for subtree in (car_gui.GENERATED, Path("dsfcars") / "traffic"):
        root = stage_dir / subtree
        if root.is_dir():
            for f in sorted(root.rglob("*")):
                if f.is_file():
                    writes.append(f.relative_to(stage_dir).as_posix())

    if not (stage_dir / car_gui.GENERATED).is_dir():
        deletes.append(car_gui.GENERATED.as_posix())
    for optional_file in (car_gui.HUD_LUA, car_gui.PICTURES_LIST, car_gui.STRINGS_LIST, car_gui.GLYPHS_LIST):
        if not (stage_dir / optional_file).is_file():
            deletes.append(optional_file.as_posix())

    return sorted(dict.fromkeys(writes)), sorted(dict.fromkeys(deletes))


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
            key = manager.install(pkg_path, force=force)
            installed_full_keys.add(key)
            removed_keys.discard(key)
            if seeded_emblem_keys is not None:
                seeded_emblem_keys.discard(key)
        elif kind == "install_unpacked":
            key = str(item["key"])
            _install_unpacked_car(manager, key, force=force)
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

    writes, deletes = _collect_staged_writes(target_dir, installed_full_keys, removed_keys) if staged else ([], [])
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
