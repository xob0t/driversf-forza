"""Runs inside Pyodide (tools/web-builder/run-car.mjs): one port_batch worker job.

The converter is used as it is; only what has no meaning in a browser is shimmed here:

- port_batch.lower_priority (os.nice / SetPriorityClass): a Web Worker has no priority.

Writes /work/web-stats.json: the worker's exit code, its wall time and the modules it
imported. Bytes read per file are counted on the JS side (run-car.mjs), where every read
of a mounted file passes.
"""

import json
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, "/repo/src")


class _NoOpThreadpoolLimits:
    def __init__(self, limits=None, user_api=None):
        self.limits = limits
        self.user_api = user_api

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def restore_original_limits(self):
        return None

    def unregister(self):
        return None


def _install_threadpoolctl_stub() -> None:
    if "threadpoolctl" in sys.modules:
        return
    try:
        import threadpoolctl  # noqa: F401
    except ImportError:
        mod = types.ModuleType("threadpoolctl")
        mod.threadpool_limits = _NoOpThreadpoolLimits  # type: ignore[attr-defined]
        mod.threadpool_info = list  # type: ignore[attr-defined]
        sys.modules["threadpoolctl"] = mod


if sys.platform == "emscripten":
    _install_threadpoolctl_stub()


def _proxy_to_bytes(obj) -> bytes:
    """Copy a Pyodide JsProxy (Uint8Array) or Python buffer into `bytes`."""
    if hasattr(obj, "to_bytes"):
        data = obj.to_bytes()
        if hasattr(obj, "destroy"):
            obj.destroy()
        return data
    return bytes(obj)


def _bytes_to_js(data: bytes):
    """Pass `bytes` cleanly to JS (as a Uint8Array in Pyodide, unchanged in CPython)."""
    try:
        from pyodide.ffi import to_js  # type: ignore[import-not-found]
    except ImportError:
        return data
    return to_js(data)


def _find_xma_bridge():
    """Find a JS/WASM FSB4 decoder registered via `pyodide.registerJsModule("dsff_xma", ...)`
    or exposed on `globalThis.dsffXmaDecoder`."""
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


def install_xma_decoder(bridge=None) -> bool:
    """Register the JS/WASM FSB4 XMA decoder with `forza_audio` when available.

    Returns True when a decoder bridge was installed, False otherwise.
    """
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


def main(job: str) -> int:
    started = time.time()
    from dsfforza.build import port_batch

    port_batch.lower_priority = lambda: None
    install_xma_decoder()
    with Path("/work/worker.log").open("w", encoding="utf-8") as out:  # what the native parent captures
        sys.stdout = sys.stderr = out
        try:
            code = port_batch.worker(Path(job))
        finally:
            sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    stats = {
        "code": code,
        "seconds": round(time.time() - started, 1),
        "python": sys.version,
        "numpy": __import__("numpy").__version__,
        "modules": sorted(m for m in sys.modules if not m.startswith("dsfforza") and "." not in m),
    }
    Path("/work/web-stats.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    return code


def gui(build: str, out: str, isos: list[str]) -> int:
    """port_batch's --gui step for a finished build folder, in this process (jobs=1: no
    render processes): gui.sp, Fonts.fchunk, hud.lua and the garage pictures into `out`."""
    import os

    from dsfforza.game import gui_assets

    os.environ["DSF_GAME_DIR"] = "/game"
    started = time.time()
    with Path(out, "gui.log").open("w", encoding="utf-8") as log:
        sys.stdout = sys.stderr = log
        try:
            gui_assets.build(
                Path(build, "dngvehicles.json"),
                Path(out),
                log=print,
                archive=Path(build, "dngvehicles.sp"),
                jobs=1,
                isos=[Path(i) for i in isos],
            )
        finally:
            sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    Path(out, "web-stats.json").write_text(json.dumps({"seconds": round(time.time() - started, 1)}), encoding="utf-8")
    return 0
