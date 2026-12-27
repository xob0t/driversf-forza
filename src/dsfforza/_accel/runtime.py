"""Library discovery, validation, loading, diagnostics and native buffer access."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import dsfforza
from dsfforza import REPO

from .abi import _C_I32, ABI_VERSION
from .signatures import _SIGNATURES

_CACHE: list[ctypes.CDLL | None] = []
_STATUS: list[AccelStatus] = []


@dataclass(frozen=True)
class AccelStatus:
    """Diagnostic state of the native accelerator DLL."""

    state: str  # "loaded", "stale", "disabled", "wrong-arch", "missing", "abi-mismatch", "load-error"
    path: Path | None = None
    abi: int | None = None
    expected_abi: int = ABI_VERSION
    detail: str = ""
    stamp: str = ""  # "current", "stale", "invalid", "unverified", ""

    @property
    def active(self) -> bool:
        return self.state == "loaded"


def _is_emscripten() -> bool:
    return sys.platform == "emscripten"


def _is_linux_x86_64() -> bool:
    return (
        sys.platform.startswith("linux")
        and platform.machine().lower() in ("x86_64", "amd64")
        and ctypes.sizeof(ctypes.c_void_p) == 8
    )


def _is_supported_platform() -> bool:
    ptr_size = ctypes.sizeof(ctypes.c_void_p)
    return (
        (sys.platform == "win32" and ptr_size == 8)
        or _is_linux_x86_64()
        or (sys.platform == "emscripten" and ptr_size == 4)
    )


def _wrong_arch_detail() -> str:
    bits = ctypes.sizeof(ctypes.c_void_p) * 8
    arch = platform.machine() or "unknown"
    return f"requires 64-bit Windows, 64-bit Linux x86_64, or Emscripten wasm32 (got {sys.platform} {arch} {bits}-bit)"


def _runtime_emscripten_platform() -> str | None:
    if not _is_emscripten():
        return None
    plat = sysconfig.get_platform()
    m = re.match(r"^emscripten[-_](\d+)[._](\d+)[._](\d+)\b", plat)
    if not m:
        return None
    return f"emscripten_{m.group(1)}_{m.group(2)}_{m.group(3)}"


def _default_lib_name() -> str:
    if _is_emscripten():
        return "dsff_accel.so"
    if sys.platform.startswith("linux"):
        return "libdsff_accel.so"
    return "dsff_accel.dll"


def _is_linux_lib(path: Path) -> bool:
    name = path.name.lower()
    if name == "libdsff_accel.so":
        return True
    return sys.platform.startswith("linux") and path.suffix.lower() == ".so" and name != "dsff_accel.so"


def _display_path(path: Path | None, repo: Path | None = None) -> str:
    if path is None:
        return _default_lib_name()
    root = REPO if repo is None else Path(repo)
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def is_checkout(repo: Path | None = None) -> bool:
    """True when `repo` is a git checkout (False for an unzipped release copy)."""
    root = REPO if repo is None else Path(repo)
    return (root / ".git").exists()


def sha256_file(path: Path) -> str:
    """Uppercase SHA-256 hex digest of `path`."""
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def sources_digest(source: Path | None = None, *, wasm: bool = False, linux: bool = False) -> str:
    """SHA-256 digest of `tools/accel/src` (skipping dot-files/dirs) and its build script(s), LF-normalized."""
    if wasm and linux:
        raise ValueError("wasm and linux cannot both be True")
    root = (REPO / "tools" / "accel") if source is None else Path(source)
    digest = hashlib.sha256()
    src_dir = root / "src"
    src_files = sorted(
        (
            p
            for p in src_dir.rglob("*")
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
        ),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    if wasm:
        scripts = [root / "build-wasm.ps1", root / "build-wasm.sh"]
    elif linux:
        scripts = [root / "build-linux.sh"]
    else:
        scripts = [root / "build.ps1"]
    files = [*src_files, *scripts]
    for path in files:
        if not path.is_file():
            continue
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def stamp_path(dll: Path) -> Path:
    """Build stamp beside the accelerator library: `dsff_accel.build.json` (DLL), `libdsff_accel.build.json` (Linux), or `dsff_accel.wasm.build.json` (WASM)."""
    path = Path(dll)
    if _is_linux_lib(path):
        name = "libdsff_accel.build.json"
    elif path.suffix.lower() == ".so":
        name = "dsff_accel.wasm.build.json"
    else:
        name = "dsff_accel.build.json"
    return path.with_name(name)


def read_stamp(dll: Path) -> dict | None:
    """Read the accelerator build stamp JSON as a dict, or None when missing/corrupt/non-dict."""
    try:
        data = json.loads(stamp_path(dll).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _check_stamp_platform(stamp: dict, *, is_wasm: bool, is_linux: bool) -> str | None:
    stamp_plat = stamp.get("platform")
    if not isinstance(stamp_plat, str) or not stamp_plat:
        return None
    if is_wasm and _is_emscripten():
        rt_plat = _runtime_emscripten_platform()
        if rt_plat is not None and stamp_plat != rt_plat:
            return f"stamp platform {stamp_plat!r} != runtime {rt_plat!r}"
    elif is_linux and _is_linux_x86_64() and stamp_plat != "linux_x86_64":
        return f"stamp platform {stamp_plat!r} != runtime 'linux_x86_64'"
    return None


def check_stamp(
    dll: Path,
    digest: str | None = None,
    *,
    repo: Path | None = None,
    abi_ok: bool | None = None,
) -> tuple[str, str]:
    """Validate `dll` against its build stamp (`dsff_accel.build.json`, `libdsff_accel.build.json`, or `dsff_accel.wasm.build.json`).

    Returns `(state, detail)` where `state` is one of:
    - `"missing"`: `dll` does not exist
    - `"unverified"`: build stamp JSON is absent
    - `"invalid"`: `abi_ok is False`, stamp JSON is corrupt/non-dict, or stamp ABI != `ABI_VERSION`
    - `"stale"`: SHA-256 differs from stamp, platform differs, or (in a checkout) `sources` differs
    - `"current"`: stamp matches SHA-256, `ABI_VERSION`, platform, and (in a checkout) `tools/accel` sources
    """
    dll = Path(dll)
    is_linux = _is_linux_lib(dll)
    is_wasm = dll.suffix.lower() == ".so" and not is_linux
    label = "WASM module" if is_wasm else ("shared library" if is_linux else "DLL")
    if not dll.is_file():
        return "missing", f"not found at {_display_path(dll, repo)}"
    if abi_ok is False:
        return "invalid", f"{label} failed ABI/load check"
    sp = stamp_path(dll)
    if not sp.is_file():
        return "unverified", f"missing {sp.name}"
    stamp = read_stamp(dll)
    if stamp is None:
        return "invalid", f"invalid {sp.name}"
    if stamp.get("abi") != ABI_VERSION:
        return "invalid", f"stamp ABI {stamp.get('abi')!r} != expected {ABI_VERSION}"
    stamp_sha = stamp.get("sha256")
    if not isinstance(stamp_sha, str) or stamp_sha.upper() != sha256_file(dll):
        return "stale", f"{label} SHA-256 does not match {sp.name}"
    plat_err = _check_stamp_platform(stamp, is_wasm=is_wasm, is_linux=is_linux)
    if plat_err is not None:
        return "stale", plat_err
    if digest is None and repo is not None and is_checkout(repo):
        accel_src = Path(repo) / "tools" / "accel"
        if (accel_src / "src").is_dir():
            digest = sources_digest(accel_src, wasm=is_wasm, linux=is_linux)
    if digest is not None and stamp.get("sources") != digest:
        return "stale", "does not match tools/accel sources"
    return "current", ""


def stamp_state(
    dll: Path,
    digest: str | None = None,
    *,
    repo: Path | None = None,
    abi_ok: bool | None = None,
) -> str:
    """Short state name from `check_stamp` (`missing`, `unverified`, `invalid`, `stale`, `current`)."""
    return check_stamp(dll, digest, repo=repo, abi_ok=abi_ok)[0]


def _free_library(lib: ctypes.CDLL) -> None:
    """Release a loaded accelerator library handle so failed/probed files are not left locked or cached."""
    handle = getattr(lib, "_handle", None)
    if not handle:
        return
    if sys.platform == "win32":
        try:
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.FreeLibrary.argtypes = [wintypes.HMODULE]
            k32.FreeLibrary.restype = wintypes.BOOL
            k32.FreeLibrary(wintypes.HMODULE(handle))
        except (OSError, AttributeError, ValueError):
            pass
    elif sys.platform.startswith("linux"):
        try:
            import _ctypes

            _ctypes.dlclose(handle)
        except (ImportError, OSError, AttributeError, ValueError):
            pass


def reset() -> None:
    """Clear the cached accelerator handle and status.

    A previously loaded `dsff_accel.dll` remains mapped in the process for lifetime safety
    (callers or ctypes wrappers may still reference it); `reset()` clears only the Python
    cache so the next `load()` or `status()` re-evaluates candidates and build stamps.
    """
    _CACHE.clear()
    _STATUS.clear()


def _dll_candidates() -> tuple[Path, ...]:
    override = os.environ.get("DSFFORZA_ACCEL_PATH")
    if override:
        return (Path(override),)
    name = _default_lib_name()
    return (
        REPO / "out" / "accel" / name,
        REPO / "plugin" / name,
    )


def _configure(lib: ctypes.CDLL) -> ctypes.CDLL:
    for name, (argtypes, restype) in _SIGNATURES.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = restype
    return lib


def _try_load_dll(path: Path, *, unload: bool) -> tuple[ctypes.CDLL | None, AccelStatus]:
    """Attempt to load `path`, verify its ABI version and exports, and optionally unload it."""
    if not _is_supported_platform():
        return None, AccelStatus(
            state="wrong-arch",
            path=path,
            detail=_wrong_arch_detail(),
        )
    if not path.is_file():
        return None, AccelStatus(state="missing", path=path, detail=f"not found at {_display_path(path)}")
    raw: ctypes.CDLL | None = None
    try:
        raw = ctypes.CDLL(str(path))
        abi_fn = raw.dsff_accel_abi_version
        abi_fn.argtypes = []
        abi_fn.restype = _C_I32
        got_abi = int(abi_fn())
        if got_abi != ABI_VERSION:
            _free_library(raw)
            return None, AccelStatus(
                state="abi-mismatch",
                path=path,
                abi=got_abi,
                expected_abi=ABI_VERSION,
                detail=f"ABI version {got_abi} != expected {ABI_VERSION}",
            )
        lib = _configure(raw)
    except (OSError, AttributeError) as exc:
        if raw is not None:
            _free_library(raw)
        return None, AccelStatus(state="load-error", path=path, detail=f"{type(exc).__name__}: {exc}")
    st = AccelStatus(state="loaded", path=path, abi=got_abi, expected_abi=ABI_VERSION)
    if unload:
        _free_library(lib)
        return None, st
    return lib, st


def probe_dll(path: Path) -> AccelStatus:
    """Check whether `path` is a loadable accelerator DLL with matching ABI, without locking it."""
    _, st = _try_load_dll(Path(path), unload=True)
    return st


def _resolve() -> None:
    if not _is_supported_platform():
        _CACHE.append(None)
        _STATUS.append(
            AccelStatus(
                state="wrong-arch",
                detail=_wrong_arch_detail(),
            )
        )
        return
    candidates = _dll_candidates()
    first_error: AccelStatus | None = None
    for path in candidates:
        if not path.is_file():
            continue
        lib, st = _try_load_dll(path, unload=False)
        if lib is not None:
            st_kind, st_detail = check_stamp(path, repo=REPO, abi_ok=True)
            if st_kind in ("stale", "invalid"):
                st = AccelStatus(
                    state="stale",
                    path=path,
                    abi=st.abi,
                    expected_abi=ABI_VERSION,
                    detail=st_detail,
                    stamp=st_kind,
                )
            else:
                st = AccelStatus(
                    state="loaded",
                    path=path,
                    abi=st.abi,
                    expected_abi=ABI_VERSION,
                    stamp=st_kind,
                )
            _CACHE.append(lib)
            _STATUS.append(st)
            return
        if first_error is None:
            first_error = st
    _CACHE.append(None)
    if first_error is not None:
        _STATUS.append(first_error)
        return
    where = ", ".join(_display_path(p) for p in candidates)
    _STATUS.append(AccelStatus(state="missing", detail=f"not found at {where}"))


def load() -> ctypes.CDLL | None:
    """Return the loaded native accelerator DLL, or None when unavailable/disabled."""
    if os.environ.get("DSFFORZA_NO_ACCEL") == "1":
        return None
    if not _CACHE:
        _resolve()
    return _CACHE[0]


def status() -> AccelStatus:
    """Return why the native accelerator is active, stale, or unavailable."""
    if os.environ.get("DSFFORZA_NO_ACCEL") == "1":
        return AccelStatus(state="disabled", detail="DSFFORZA_NO_ACCEL=1")
    if not _STATUS:
        _resolve()
    return _STATUS[0]


def reuse_safe() -> bool:
    """Check the loaded accelerator and what fresh workers could load, without
    loading or locking a library just to read the builder version."""
    if os.environ.get("DSFFORZA_NO_ACCEL") == "1" or not _is_supported_platform():
        return True
    if _STATUS and _STATUS[0].state in ("loaded", "stale") and _STATUS[0].stamp != "current":
        return False
    try:
        return all(stamp_state(path, repo=REPO) in ("missing", "current") for path in _dll_candidates())
    except OSError:
        return False


def _guidance(repo: Path | None, *, verb: str = "Build") -> str:
    if _is_emscripten():
        if is_checkout(repo):
            return f"{verb} it with tools/accel/build-wasm.ps1 (or build-wasm.sh)"
        return "Ensure plugin/dsff_accel.so is mounted alongside the web builder."
    if sys.platform.startswith("linux"):
        if is_checkout(repo):
            return f"{verb} it with tools/accel/build-linux.sh"
        return "Ensure plugin/libdsff_accel.so is present alongside the installation."
    if is_checkout(repo):
        return rf"{verb} it with .\tools\accel\build.ps1"
    return r"Check your antivirus quarantine for plugin\dsff_accel.dll or unzip the release archive again."


def _stale_warning(st: AccelStatus, repo: Path | None) -> str:
    loc = _display_path(st.path, repo)
    if _is_emscripten():
        if is_checkout(repo):
            return (
                f"WARNING: native accelerator ({loc}) is stale ({st.detail}); "
                "rebuild it with tools/accel/build-wasm.ps1 (or build-wasm.sh)"
            )
        return (
            f"WARNING: native accelerator ({loc}) failed integrity check ({st.detail}); "
            "refresh plugin/dsff_accel.so and plugin/dsff_accel.wasm.build.json."
        )
    if sys.platform.startswith("linux"):
        if is_checkout(repo):
            return (
                f"WARNING: native accelerator ({loc}) is stale ({st.detail}); "
                "rebuild it with tools/accel/build-linux.sh"
            )
        return (
            f"WARNING: native accelerator ({loc}) failed integrity check ({st.detail}); "
            "rebuild or refresh plugin/libdsff_accel.so and plugin/libdsff_accel.build.json."
        )
    if is_checkout(repo):
        return (
            f"WARNING: native accelerator ({loc}) is stale ({st.detail}); "
            r"rebuild it with .\tools\accel\build.ps1"
        )
    return (
        f"WARNING: native accelerator ({loc}) failed integrity check ({st.detail}); "
        r"re-extract plugin\dsff_accel.dll and plugin\dsff_accel.build.json from the release archive."
    )


def warning(st: AccelStatus | None = None, *, repo: Path | None = None) -> str | None:
    """Single-line warning when the accelerator is stale or unavailable (None when loaded or disabled)."""
    st = dsfforza._accel.status() if st is None else st
    if st.state in ("loaded", "disabled"):
        return None
    lib_name = _default_lib_name()
    if st.state == "wrong-arch":
        return (
            f"WARNING: native accelerator ({lib_name}) is not active ({st.detail}); "
            "falling back to pure Python (~5x slower)."
        )
    if st.state == "stale":
        return _stale_warning(st, repo)
    if st.state == "abi-mismatch":
        return (
            f"WARNING: native accelerator ({lib_name}) is not active "
            f"({_display_path(st.path, repo)}: {st.detail}); falling back to pure Python (~5x slower). "
            f"{_guidance(repo, verb='Rebuild')}"
        )
    if st.state == "load-error":
        return (
            f"WARNING: native accelerator ({lib_name}) is not active "
            f"(failed to load {_display_path(st.path, repo)}: {st.detail}); falling back to pure Python (~5x slower). "
            f"{_guidance(repo, verb='Rebuild')}"
        )
    return (
        f"WARNING: native accelerator ({lib_name}) is not active ({st.detail}); "
        f"falling back to pure Python (~5x slower). {_guidance(repo, verb='Build')}"
    )


def describe(st: AccelStatus | None = None, *, repo: Path | None = None) -> str:
    """Concise status line for logs and banners."""
    st = dsfforza._accel.status() if st is None else st
    if st.active:
        return f"native accelerator: {_display_path(st.path, repo)} (ABI v{st.abi})"
    if st.state == "disabled":
        return "native accelerator: disabled (DSFFORZA_NO_ACCEL=1)"
    return warning(st, repo=repo) or f"native accelerator: {st.state}"


def warn_if_unavailable(stream=None, *, repo: Path | None = None) -> str | None:
    """Emit a single-line warning when the accelerator is stale or unavailable (silent when loaded/disabled)."""
    msg = warning(repo=repo)
    if msg:
        print(msg, file=sys.stderr if stream is None else stream, flush=True)
    return msg


def _take_array(ptr_val: int, count: int, dtype) -> np.ndarray:
    """Copy `count` elements from a native buffer; caller's `finally` owns freeing `ptr_val`."""
    if count > 0 and not ptr_val:
        raise ValueError("native accelerator returned null buffer for positive count")
    arr = np.empty(count, dtype=dtype)
    if count and ptr_val:
        ctypes.memmove(arr.ctypes.data, ptr_val, arr.nbytes)
    return arr


def _load_kernel() -> ctypes.CDLL | None:
    # Look up load (and status above) on the public package at call time.
    # This keeps both hooks replaceable without importing the facade during initialization.
    return dsfforza._accel.load()


def _load_track4() -> ctypes.CDLL | None:
    return _load_kernel()
