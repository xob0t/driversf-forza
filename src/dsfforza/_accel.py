"""Optional native accelerator (`dsff_accel.dll` on 64-bit Windows, `dsff_accel.so` on Emscripten wasm32).

Built by `tools/accel/build.ps1` (MSVC x64) or `tools/accel/build-wasm.ps1` / `build-wasm.sh`
(Emscripten 5.0.3 SIDE_MODULE). Every kernel matches the pure-Python/NumPy implementation
bit-for-bit under strict IEEE-754 semantics (`/fp:precise` or `-fno-fast-math -ffp-contract=off`).
If the library is missing, wrong architecture, ABI-mismatched, or disabled via
`DSFFORZA_NO_ACCEL=1`, `load()` returns `None` and callers fall back transparently to Python/NumPy.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO

ABI_VERSION = 17

_C_VOID_P = ctypes.c_void_p
_C_I8 = ctypes.c_int8
_C_I16 = ctypes.c_int16
_C_I32 = ctypes.c_int32
_C_I64 = ctypes.c_int64
_C_FLT = ctypes.c_float
_C_DBL = ctypes.c_double
_C_U8_P = ctypes.POINTER(ctypes.c_uint8)
_C_I8_P = ctypes.POINTER(ctypes.c_int8)
_C_I16_P = ctypes.POINTER(ctypes.c_int16)
_C_I32_P = ctypes.POINTER(ctypes.c_int32)
_C_I64_P = ctypes.POINTER(ctypes.c_int64)
_C_FLT_P = ctypes.POINTER(ctypes.c_float)
_C_DBL_P = ctypes.POINTER(ctypes.c_double)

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


def _is_supported_platform() -> bool:
    ptr_size = ctypes.sizeof(ctypes.c_void_p)
    return (sys.platform == "win32" and ptr_size == 8) or (sys.platform == "emscripten" and ptr_size == 4)


def _runtime_emscripten_platform() -> str | None:
    if not _is_emscripten():
        return None
    plat = sysconfig.get_platform()
    m = re.match(r"^emscripten[-_](\d+)[._](\d+)[._](\d+)\b", plat)
    if not m:
        return None
    return f"emscripten_{m.group(1)}_{m.group(2)}_{m.group(3)}"


def _default_lib_name() -> str:
    return "dsff_accel.so" if _is_emscripten() else "dsff_accel.dll"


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


def sources_digest(source: Path | None = None, *, wasm: bool = False) -> str:
    """SHA-256 digest of `tools/accel/src` (skipping dot-files/dirs) and its build script(s), LF-normalized."""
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
    scripts = [root / "build-wasm.ps1", root / "build-wasm.sh"] if wasm else [root / "build.ps1"]
    files = [*src_files, *scripts]
    for path in files:
        if not path.is_file():
            continue
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def stamp_path(dll: Path) -> Path:
    """Build stamp beside the accelerator library: `dsff_accel.build.json` (DLL) or `dsff_accel.wasm.build.json` (WASM)."""
    path = Path(dll)
    name = "dsff_accel.wasm.build.json" if path.suffix.lower() == ".so" else "dsff_accel.build.json"
    return path.with_name(name)


def read_stamp(dll: Path) -> dict | None:
    """Read the accelerator build stamp JSON as a dict, or None when missing/corrupt/non-dict."""
    try:
        data = json.loads(stamp_path(dll).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def check_stamp(
    dll: Path,
    digest: str | None = None,
    *,
    repo: Path | None = None,
    abi_ok: bool | None = None,
) -> tuple[str, str]:
    """Validate `dll` against its build stamp (`dsff_accel.build.json` or `dsff_accel.wasm.build.json`).

    Returns `(state, detail)` where `state` is one of:
    - `"missing"`: `dll` does not exist
    - `"unverified"`: build stamp JSON is absent
    - `"invalid"`: `abi_ok is False`, stamp JSON is corrupt/non-dict, or stamp ABI != `ABI_VERSION`
    - `"stale"`: SHA-256 differs from stamp, platform differs on Emscripten, or (in a checkout) `sources` differs
    - `"current"`: stamp matches SHA-256, `ABI_VERSION`, platform (on Emscripten), and (in a checkout) `tools/accel` sources
    """
    dll = Path(dll)
    is_wasm = dll.suffix.lower() == ".so"
    label = "WASM module" if is_wasm else "DLL"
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
    if is_wasm and _is_emscripten():
        stamp_plat = stamp.get("platform")
        rt_plat = _runtime_emscripten_platform()
        if isinstance(stamp_plat, str) and stamp_plat and rt_plat is not None and stamp_plat != rt_plat:
            return "stale", f"stamp platform {stamp_plat!r} != runtime {rt_plat!r}"
    if digest is None and repo is not None and is_checkout(repo):
        accel_src = Path(repo) / "tools" / "accel"
        if (accel_src / "src").is_dir():
            digest = sources_digest(accel_src, wasm=is_wasm)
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
    """Release a loaded Windows DLL handle so failed/probed files are not left locked."""
    handle = getattr(lib, "_handle", None)
    if sys.platform != "win32" or not handle:
        return
    try:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.FreeLibrary.argtypes = [wintypes.HMODULE]
        k32.FreeLibrary.restype = wintypes.BOOL
        k32.FreeLibrary(wintypes.HMODULE(handle))
    except (OSError, AttributeError, ValueError):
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


_SIGNATURES: dict[str, tuple[list, object]] = {
    "dsff_accel_abi_version": ([], _C_I32),
    "dsff_accel_free": ([_C_VOID_P], None),
    "dsff_visibility_raster": ([_C_DBL_P, _C_I64_P, _C_I64, _C_I32, _C_DBL_P, _C_I64_P, _C_U8_P, _C_U8_P], None),
    "dsff_visible_triangles_eye": (
        [_C_DBL_P, _C_DBL_P, _C_DBL_P, _C_U8_P, _C_I64, _C_I32, _C_DBL, _C_DBL, _C_U8_P],
        _C_I32,
    ),
    "dsff_triangles_cells": (
        [_C_I64, _C_I64, _C_DBL_P, _C_I64, _C_I64_P, ctypes.POINTER(_C_VOID_P), ctypes.POINTER(_C_VOID_P)],
        _C_I64,
    ),
    "dsff_texels_many": (
        [
            _C_DBL_P,
            _C_I64,
            _C_I64_P,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_lenses_intersect": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_lenses_closing": ([_C_DBL_P, _C_DBL_P, _C_I64, _C_DBL, _C_DBL_P], _C_I32),
    "dsff_dds_colour_blocks": ([_C_U8_P, _C_I64, _C_U8_P], None),
    "dsff_dds_alpha_blocks": ([_C_U8_P, _C_I64, _C_U8_P], None),
    "dsff_dds_encode_dxt1": ([_C_U8_P, _C_I32, _C_I32, _C_U8_P], None),
    "dsff_dds_encode_dxt5": ([_C_U8_P, _C_I32, _C_I32, _C_U8_P], None),
    "dsff_dds_decode_rgba": ([_C_U8_P, _C_I32, _C_I32, _C_I32, _C_U8_P], None),
    "dsff_dds_downsample_rgba": ([_C_U8_P, _C_I32, _C_I32, _C_U8_P], _C_I32),
    "dsff_xds_untile": ([_C_U8_P, _C_I64, _C_I32, _C_I32, _C_I32, _C_U8_P], _C_I32),
    "dsff_wheel_turn": ([_C_DBL_P, _C_I64, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P], _C_I32),
    "dsff_wheel_rays": (
        [_C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_I32, _C_I32, _C_DBL, _C_DBL_P],
        _C_I32,
    ),
    "dsff_wheel_face_raster": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_I32,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_DBL,
            _C_I64_P,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_body_sky": (
        [_C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_DBL_P],
        _C_I32,
    ),
    "dsff_body_sky_bvh_create": ([_C_DBL_P, _C_I64], _C_VOID_P),
    "dsff_body_sky_bvh_destroy": ([_C_VOID_P], None),
    "dsff_body_sky_bvh_query": (
        [_C_VOID_P, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_DBL_P],
        _C_I32,
    ),
    "dsff_ray_hits_bvh": (
        [_C_VOID_P, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL, _C_DBL_P, _C_I32, _C_I32, _C_I32, _C_U8_P],
        _C_I32,
    ),
    "dsff_dash_curves_raster": ([_C_FLT_P, _C_I32, _C_I32, _C_DBL_P, _C_DBL_P, _C_I64], None),
    "dsff_dash_curves_raster_signed": ([_C_FLT_P, _C_I32, _C_I32, _C_DBL_P, _C_DBL_P, _C_I64, _C_I32], None),
    "dsff_dash_mesh_dedup": (
        [
            _C_I64_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_dash_sample_bilinear_f64": ([_C_FLT_P, _C_I32, _C_I32, _C_I32, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P], None),
    "dsff_dash_sample_bilinear_f32": ([_C_FLT_P, _C_I32, _C_I32, _C_I32, _C_FLT_P, _C_FLT_P, _C_I64, _C_DBL_P], None),
    "dsff_dash_blend": ([_C_FLT_P, _C_FLT_P, _C_I64, _C_FLT_P, _C_I64, _C_FLT_P, _C_I64, _C_I32, _C_I32, _C_I32], None),
    "dsff_dash_blur": ([_C_FLT_P, _C_I32, _C_I32, _C_FLT_P, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_FLT_P], _C_I32),
    "dsff_dash_tex_sample_sep": (
        [_C_FLT_P, _C_I32, _C_I32, _C_I32, _C_FLT_P, _C_I32, _C_FLT_P, _C_I32, _C_FLT_P],
        _C_I32,
    ),
    "dsff_dash_blend_sparse": (
        [
            _C_FLT_P,
            _C_FLT_P,
            _C_I64,
            _C_I64,
            _C_I32,
            _C_I32,
            _C_I32_P,
            _C_I32_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_I64,
            _C_I32,
            _C_I32,
        ],
        None,
    ),
    "dsff_plates_depth_map": (
        [
            _C_DBL_P,
            _C_I8_P,
            _C_I8_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_I32,
            _C_DBL_P,
            _C_I8_P,
            _C_I8_P,
            _C_I32_P,
            _C_U8_P,
        ],
        None,
    ),
    "dsff_sound_sweep_loop": (
        [_C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL_P, _C_DBL_P, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P],
        _C_I32,
    ),
    "dsff_ima_encode_blocks": ([_C_I32_P, _C_I32_P, _C_I64, _C_I32_P, _C_I64_P, _C_DBL_P], None),
    "dsff_ima_decode_blocks": ([_C_U8_P, _C_I64, _C_I64_P], None),
    "dsff_ima_lookahead_blocks": ([_C_I32_P, _C_U8_P, _C_I64, _C_I64_P, _C_I64], _C_I32),
    "dsff_wheel_side_depth_scatter": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_U8_P,
            _C_DBL_P,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
        ],
        _C_I64,
    ),
    "dsff_triangles_texels": (
        [_C_U8_P, _C_I64, _C_I64, _C_I64, _C_DBL_P, _C_I64, _C_I64_P, ctypes.POINTER(_C_VOID_P)],
        _C_I64,
    ),
    "dsff_single_link": ([_C_DBL_P, _C_I64, _C_DBL, _C_I32_P], _C_I32),
    "dsff_plates_rest": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_DBL_P,
            _C_I32,
            _C_DBL,
            _C_I32_P,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_cutout_tri": (
        [
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_DBL_P,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_DBL,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_glass_filled_and_rim": (
        [
            _C_I32_P,
            _C_I32_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I32_P,
            _C_I32_P,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_glass_pane_past_batch": (
        [
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_I32,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I64,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_glass_pane_lift_batch": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_I64,
            _C_U8_P,
            _C_DBL_P,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_glass_fin_heights": ([_C_DBL_P, _C_I64, _C_DBL_P, _C_DBL, _C_DBL_P], _C_I32),
    "dsff_trim_fill_views": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_DBL_P,
            _C_I32,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32_P,
            _C_I32_P,
            ctypes.POINTER(_C_DBL_P),
        ],
        None,
    ),
    "dsff_trim_classify_batch": (
        [
            _C_I16_P,
            _C_I32,
            _C_I64_P,
            _C_I64,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_I8_P,
        ],
        _C_I32,
    ),
    "dsff_car_render_fragments": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_I32,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_car_render_fragments_v2": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_I32,
            _C_I32,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_car_render_opaque": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64_P,
            _C_I64,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_FLT_P,
            _C_I64_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_U8_P,
            _C_DBL,
            _C_DBL,
            _C_DBL,
        ],
        None,
    ),
    "dsff_car_render_opaque_alpha": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64_P,
            _C_I64,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_FLT_P,
            _C_I64_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_U8_P,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_FLT_P,
            _C_I32_P,
            _C_I64_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32,
            _C_U8_P,
        ],
        None,
    ),
    "dsff_car_render_coverage": (
        [
            _C_FLT_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_cov_iou_grid": (
        [
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_U8_P,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_I64,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I64,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_zbuffer_fragments": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_dash_quad_blend_sep": (
        [
            _C_FLT_P,
            _C_FLT_P,
            _C_I64,
            _C_FLT_P,
            _C_I32,
            _C_I32,
            _C_FLT_P,
            _C_I32,
            _C_FLT_P,
            _C_I32,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            _C_I32_P,
            _C_I32_P,
        ],
        _C_I32,
    ),
    "dsff_dash_shade_mesh": (
        [
            _C_I32_P,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_I32,
            _C_FLT_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_dash_rgb_to_u8": ([_C_FLT_P, _C_I64, _C_U8_P, _C_I64, _C_I32, _C_I32], None),
    "dsff_dash_write_image_ss2": ([_C_FLT_P, _C_I64, _C_U8_P, _C_I64, _C_I32, _C_I32], None),
    "dsff_dash_rpm_diff": (
        [
            _C_I32,
            _C_I64,
            _C_I32,
            ctypes.c_uint8,
            _C_FLT,
            _C_U8_P,
            _C_U8_P,
            _C_U8_P,
            _C_U8_P,
            _C_I32_P,
            _C_FLT_P,
            _C_I32_P,
            _C_U8_P,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_car_render_project": (
        [
            _C_FLT_P,
            _C_FLT_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_U8_P,
            _C_U8_P,
        ],
        None,
    ),
    "dsff_car_render_surface": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
        ],
        None,
    ),
    "dsff_car_render_shadow": (
        [
            _C_I64_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
        ],
        None,
    ),
    "dsff_grid_nearest": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64,
            _C_I64_P,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_DBL_P,
            _C_I64_P,
            _C_I64_P,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_grid_create": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64,
            _C_I64_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64,
            _C_I64_P,
        ],
        _C_VOID_P,
    ),
    "dsff_grid_nearest_handle": (
        [_C_VOID_P, _C_DBL_P, _C_I64, _C_I32, _C_DBL, _C_DBL_P, _C_I64_P, _C_I64_P, _C_U8_P],
        _C_I32,
    ),
    "dsff_grid_destroy": ([_C_VOID_P], None),
    "dsff_refine_box": (
        [
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_U8_P,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_I64,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_body_sky_bvh_query_mt": (
        [_C_VOID_P, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_I32, _C_DBL_P],
        _C_I32,
    ),
    "dsff_body_sky_mt": (
        [_C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_I32, _C_DBL_P],
        _C_I32,
    ),
    "dsff_dash_quad_layer_box": (
        [
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            _C_FLT,
            _C_FLT_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32_P,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I32,
    ),
    "dsff_dash_tjunction_hits": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32_P,
            _C_I64,
            _C_I64_P,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_uv1_lookup_handle": (
        [
            _C_VOID_P,
            _C_I64_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_U8_P,
            _C_DBL_P,
            _C_I64,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64_P,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_damage_votes_create": (
        [_C_DBL_P, _C_DBL_P, _C_DBL_P, _C_I64_P, _C_I64_P, _C_I32_P, _C_I32_P, _C_I64],
        _C_VOID_P,
    ),
    "dsff_damage_votes_query": (
        [_C_VOID_P, _C_DBL_P, _C_U8_P, _C_DBL_P, _C_I64, _C_DBL, _C_DBL, _C_I32, _C_DBL, _C_I32_P, _C_U8_P],
        _C_I32,
    ),
    "dsff_damage_votes_destroy": ([_C_VOID_P], None),
    "dsff_exposed_smooth_labels": (
        [_C_I32_P, _C_DBL_P, _C_I64_P, _C_I64, _C_I32, _C_DBL, _C_I32, _C_DBL, _C_I32_P],
        _C_I32,
    ),
    "dsff_encode_vertices": (
        [_C_I32, _C_DBL_P, _C_DBL_P, _C_DBL_P, _C_DBL_P, _C_U8_P, _C_DBL_P, _C_I64, _C_DBL, _C_U8_P],
        _C_I32,
    ),
    "dsff_plate_coverage": (
        [
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I64_P,
            _C_I64_P,
            _C_I32_P,
            _C_I32,
            _C_I32_P,
        ],
        _C_I32,
    ),
    "dsff_exposed_ray_visibility": (
        [
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_I8_P,
            _C_I64,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_DBL_P,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    "dsff_uv1_lookup": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_U8_P,
            _C_DBL_P,
            _C_I64_P,
            _C_I64_P,
            _C_I64,
            _C_DBL,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64_P,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_damage_votes": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64_P,
            _C_I64_P,
            _C_I32_P,
            _C_I32_P,
            _C_I64,
            _C_DBL_P,
            _C_U8_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_DBL,
            _C_I32_P,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_border_motion": (
        [_C_DBL_P, _C_I32_P, _C_I64, _C_DBL, _C_I32_P],
        _C_I32,
    ),
    "dsff_lzx_decompress": (
        [_C_U8_P, _C_I64, _C_U8_P, _C_I64, _C_I32, _C_I64_P],
        _C_I32,
    ),
    "dsff_harmonic_fill": (
        [_C_DBL_P, _C_U8_P, _C_I32, _C_I32, _C_I32, _C_DBL, _C_DBL],
        _C_I32,
    ),
    "dsff_backdrop_median": (
        [_C_U8_P, _C_U8_P, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_U8_P, _C_U8_P],
        _C_I32,
    ),
    "dsff_match_glyph": (
        [
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL_P,
            _C_I32_P,
            _C_I32_P,
        ],
        _C_I32,
    ),
    "dsff_emblem_cluster_3d": (
        [_C_DBL_P, _C_I64, _C_DBL, _C_I32_P],
        _C_I32,
    ),
    "dsff_emblem_rasterize": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_U8_P,
            _C_I64,
            _C_DBL_P,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_U8_P,
            _C_FLT_P,
        ],
        _C_I32,
    ),
    "dsff_car_render_shade_studio": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_FLT_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I64,
            _C_DBL_P,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_DBL,
            _C_I32,
            _C_I32,
            _C_FLT_P,
            _C_I32,
            _C_FLT_P,
            _C_FLT_P,
            _C_DBL,
            _C_DBL,
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_FLT_P,
            _C_FLT_P,
            _C_FLT_P,
            _C_FLT_P,
        ],
        _C_I32,
    ),
    "dsff_paint_solve": (
        [_C_DBL_P, _C_DBL, _C_DBL, _C_I32, _C_DBL_P, _C_DBL_P, _C_I32, _C_DBL_P],
        _C_I32,
    ),
    "dsff_dash_edram_to_srgb_u8": (
        [_C_FLT_P, _C_I64, _C_I32, _C_I64, _C_U8_P, _C_I32, _C_U8_P, _C_I64],
        _C_I32,
    ),
    "dsff_dash_downsample_2x2": (
        [_C_FLT_P, _C_I64, _C_I32, _C_I32, _C_I32, _C_FLT_P],
        _C_I32,
    ),
    "dsff_gr2_deltas": (
        [
            _C_I32,
            _C_I32_P,
            _C_U8_P,
            _C_DBL_P,
            _C_I32_P,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32_P,
            _C_DBL_P,
            _C_DBL,
            _C_DBL_P,
        ],
        _C_I32,
    ),
    # --- TRACK 3 ---
    "dsff_atlas_render_block": (
        [
            _C_U8_P,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_I32,
            _C_I32,
            _C_DBL,
            _C_I32,
            _C_DBL,
            _C_DBL,
            _C_U8_P,
            _C_U8_P,
            _C_I32,
            _C_U8_P,
            _C_U8_P,
            _C_I32,
            _C_U8_P,
        ],
        _C_I32,
    ),
    "dsff_dds_encode_mips": (
        [_C_U8_P, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, _C_U8_P],
        _C_I32,
    ),
    "dsff_dash_static_detail": (
        [_C_FLT_P, _C_I32, _C_I32, _C_I32, _C_I32_P, _C_U8_P, _C_FLT_P, _C_I32, _C_FLT, _C_U8_P],
        _C_I32,
    ),
    "dsff_dash_partition_component": (
        [
            _C_DBL_P,
            _C_DBL_P,
            _C_I32,
            _C_I32,
            _C_DBL_P,
            _C_DBL_P,
            _C_DBL_P,
            _C_I32_P,
            _C_I32,
            _C_DBL_P,
            _C_I32_P,
            _C_I32,
            _C_DBL_P,
            _C_I32,
            _C_DBL_P,
            _C_I32_P,
            _C_I32_P,
            _C_I32,
            _C_DBL_P,
            _C_I32_P,
            _C_I32,
            _C_DBL_P,
            _C_I32_P,
            _C_I32,
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
            ctypes.POINTER(_C_VOID_P),
        ],
        _C_I64,
    ),
    "dsff_dash_luminance_stats": (
        [_C_U8_P, _C_I32, _C_I32, _C_I32, _C_U8_P, _C_I32, _C_I32, _C_I32, _C_DBL_P, _C_DBL_P],
        _C_I64,
    ),
}


def _configure(lib: ctypes.CDLL) -> ctypes.CDLL:
    for name, (argtypes, restype) in _SIGNATURES.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = restype
    return lib


def _try_load_dll(path: Path, *, unload: bool) -> tuple[ctypes.CDLL | None, AccelStatus]:
    """Attempt to load `path`, verify its ABI version and exports, and optionally unload it."""
    if not _is_supported_platform():
        bits = ctypes.sizeof(ctypes.c_void_p) * 8
        return None, AccelStatus(
            state="wrong-arch",
            path=path,
            detail=f"requires 64-bit Windows or Emscripten wasm32 (got {sys.platform} {bits}-bit)",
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
        bits = ctypes.sizeof(ctypes.c_void_p) * 8
        _CACHE.append(None)
        _STATUS.append(
            AccelStatus(
                state="wrong-arch",
                detail=f"requires 64-bit Windows or Emscripten wasm32 (got {sys.platform} {bits}-bit)",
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


def _guidance(repo: Path | None, *, verb: str = "Build") -> str:
    if _is_emscripten():
        if is_checkout(repo):
            return f"{verb} it with tools/accel/build-wasm.ps1 (or build-wasm.sh)"
        return "Ensure plugin/dsff_accel.so is mounted alongside the web builder."
    if is_checkout(repo):
        return rf"{verb} it with .\tools\accel\build.ps1"
    return r"Check your antivirus quarantine for plugin\dsff_accel.dll or unzip the release archive again."


def warning(st: AccelStatus | None = None, *, repo: Path | None = None) -> str | None:
    """Single-line warning when the accelerator is stale or unavailable (None when loaded or disabled)."""
    st = status() if st is None else st
    if st.state in ("loaded", "disabled"):
        return None
    lib_name = _default_lib_name()
    if st.state == "wrong-arch":
        return (
            f"WARNING: native accelerator ({lib_name}) is not active ({st.detail}); "
            "falling back to pure Python (~5x slower)."
        )
    if st.state == "stale":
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
        if is_checkout(repo):
            return (
                f"WARNING: native accelerator ({loc}) is stale ({st.detail}); "
                r"rebuild it with .\tools\accel\build.ps1"
            )
        return (
            f"WARNING: native accelerator ({loc}) failed integrity check ({st.detail}); "
            r"re-extract plugin\dsff_accel.dll and plugin\dsff_accel.build.json from the release archive."
        )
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
    st = status() if st is None else st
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


def visibility_raster(parts: np.ndarray, owner: np.ndarray, resolution: int, depth: np.ndarray, ids=None):
    lib = load()
    if lib is None or resolution <= 0:
        return None
    parts_c = np.ascontiguousarray(parts, dtype=np.float64)
    owner_c = np.ascontiguousarray(owner, dtype=np.int64)
    if parts_c.ndim != 3 or parts_c.shape[1:] != (3, 3) or owner_c.ndim != 1 or len(owner_c) != len(parts_c):
        return None
    n_cells = int(resolution) * int(resolution)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float64 or depth.size != n_cells:
        return None
    if ids is not None and (
        not ids.flags.c_contiguous or not ids.flags.writeable or ids.dtype != np.int64 or ids.size != n_cells
    ):
        return None
    n_parts = len(parts_c)
    covered = np.zeros(n_parts, dtype=np.uint8)
    bbox = np.zeros(n_parts, dtype=np.uint8)
    ids_p = ids.ctypes.data_as(_C_I64_P) if ids is not None else ctypes.cast(0, _C_I64_P)
    lib.dsff_visibility_raster(
        parts_c.ctypes.data_as(_C_DBL_P),
        owner_c.ctypes.data_as(_C_I64_P),
        n_parts,
        int(resolution),
        depth.ctypes.data_as(_C_DBL_P),
        ids_p,
        covered.ctypes.data_as(_C_U8_P),
        bbox.ctypes.data_as(_C_U8_P),
    )
    return covered.view(bool), bbox.view(bool)


def visible_triangles_eye(
    rx: np.ndarray,
    ry: np.ndarray,
    rz: np.ndarray,
    glass: np.ndarray,
    resolution: int,
    near_plane: float,
    tiny_slack: float,
    seen: np.ndarray,
) -> bool:
    lib = load()
    if lib is None:
        return False
    rx_c = np.ascontiguousarray(rx, dtype=np.float64)
    ry_c = np.ascontiguousarray(ry, dtype=np.float64)
    rz_c = np.ascontiguousarray(rz, dtype=np.float64)
    gl_c = np.ascontiguousarray(glass, dtype=np.uint8)
    if not seen.flags.c_contiguous or seen.dtype != np.bool_:
        return False
    seen_u8 = seen.view(np.uint8)
    rc = lib.dsff_visible_triangles_eye(
        rx_c.ctypes.data_as(_C_DBL_P),
        ry_c.ctypes.data_as(_C_DBL_P),
        rz_c.ctypes.data_as(_C_DBL_P),
        gl_c.ctypes.data_as(_C_U8_P),
        len(rx_c),
        int(resolution),
        float(near_plane),
        float(tiny_slack),
        seen_u8.ctypes.data_as(_C_U8_P),
    )
    return rc == 0


def triangles_cells(height: int, width: int, pts: np.ndarray):
    lib = load()
    if lib is None or height <= 0 or width <= 0:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    if pts_c.ndim != 3 or pts_c.shape[1:] != (3, 2):
        return None
    n = len(pts_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    rows_p = _C_VOID_P()
    cols_p = _C_VOID_P()
    try:
        total = lib.dsff_triangles_cells(
            int(height),
            int(width),
            pts_c.ctypes.data_as(_C_DBL_P),
            n,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(rows_p),
            ctypes.byref(cols_p),
        )
        if total < 0:
            raise MemoryError("dsff_triangles_cells allocation failed")
        rows = _take_array(rows_p.value or 0, total, np.int64)
        cols = _take_array(cols_p.value or 0, total, np.int64)
    finally:
        if rows_p.value:
            lib.dsff_accel_free(rows_p.value)
        if cols_p.value:
            lib.dsff_accel_free(cols_p.value)
    return rows, cols, offsets.astype(np.intp, copy=False)


def texels_many(uv_px: np.ndarray):
    lib = load()
    if lib is None:
        return None
    uv_c = np.ascontiguousarray(uv_px, dtype=np.float64)
    if uv_c.ndim != 3 or uv_c.shape[1:] != (3, 2):
        return None
    n = len(uv_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    ix_p, iy_p, bary_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        total = lib.dsff_texels_many(
            uv_c.ctypes.data_as(_C_DBL_P),
            n,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(ix_p),
            ctypes.byref(iy_p),
            ctypes.byref(bary_p),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_texels_many allocation failed")
        ix = _take_array(ix_p.value or 0, total, np.int64)
        iy = _take_array(iy_p.value or 0, total, np.int64)
        bary = _take_array(bary_p.value or 0, total * 3, np.float64).reshape(total, 3)
    finally:
        for p in (ix_p, iy_p, bary_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ix, iy, bary, offsets.astype(np.intp, copy=False)


def lenses_intersect(origins, dirs, v0, e1, e2, lo, hi, ray_depth: float, group_margin: float):
    """Legacy lens-bake ray-triangle intersection kernel (retained for dsff_accel ABI 10 compatibility)."""
    lib = load()
    if lib is None:
        return None
    arrays = [np.asarray(a) for a in (origins, dirs, v0, e1, e2, lo, hi)]
    if any(a.dtype != np.float64 or a.ndim != 2 or a.shape[1] != 3 for a in arrays):
        return None
    o_c, d_c, v0_c, e1_c, e2_c, lo_c, hi_c = (np.ascontiguousarray(a, dtype=np.float64) for a in arrays)
    if len(o_c) != len(d_c) or not (len(v0_c) == len(e1_c) == len(e2_c) == len(lo_c) == len(hi_c)):
        return None
    ri_p, ti_p, t_p, u_p, v_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        hits = lib.dsff_lenses_intersect(
            o_c.ctypes.data_as(_C_DBL_P),
            d_c.ctypes.data_as(_C_DBL_P),
            len(o_c),
            v0_c.ctypes.data_as(_C_DBL_P),
            e1_c.ctypes.data_as(_C_DBL_P),
            e2_c.ctypes.data_as(_C_DBL_P),
            lo_c.ctypes.data_as(_C_DBL_P),
            hi_c.ctypes.data_as(_C_DBL_P),
            len(v0_c),
            float(ray_depth),
            float(group_margin),
            ctypes.byref(ri_p),
            ctypes.byref(ti_p),
            ctypes.byref(t_p),
            ctypes.byref(u_p),
            ctypes.byref(v_p),
        )
        if hits < 0:
            raise MemoryError("dsff_lenses_intersect allocation failed")
        ri = _take_array(ri_p.value or 0, hits, np.int64).astype(np.intp, copy=False)
        ti = _take_array(ti_p.value or 0, hits, np.int64).astype(np.intp, copy=False)
        ts = _take_array(t_p.value or 0, hits, np.float64)
        us = _take_array(u_p.value or 0, hits, np.float64)
        vs = _take_array(v_p.value or 0, hits, np.float64)
    finally:
        for p in (ri_p, ti_p, t_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ri, ti, ts, us, vs


def lenses_closing(pos: np.ndarray, values: np.ndarray, radius: float) -> np.ndarray | None:
    """Legacy lens-bake morphological closing kernel (retained for dsff_accel ABI 10 compatibility)."""
    lib = load()
    if lib is None or pos.dtype != np.float64:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float64).reshape(-1, 3)
    val_c = np.ascontiguousarray(values, dtype=np.float64).reshape(-1)
    out = np.empty(len(pos_c), dtype=np.float64)
    rc = lib.dsff_lenses_closing(
        pos_c.ctypes.data_as(_C_DBL_P),
        val_c.ctypes.data_as(_C_DBL_P),
        len(pos_c),
        float(radius),
        out.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return out.astype(values.dtype, copy=False)


def dds_colour_blocks(px: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    px_c = np.ascontiguousarray(px, dtype=np.uint8)
    if px_c.size % 48 != 0:
        return None
    px_c = px_c.reshape(-1, 16, 3)
    out = np.empty((len(px_c), 8), dtype=np.uint8)
    lib.dsff_dds_colour_blocks(px_c.ctypes.data_as(_C_U8_P), len(px_c), out.ctypes.data_as(_C_U8_P))
    return out


def dds_alpha_blocks(alpha: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    a_c = np.ascontiguousarray(alpha, dtype=np.uint8)
    if a_c.size % 16 != 0:
        return None
    a_c = a_c.reshape(-1, 16)
    out = np.empty((len(a_c), 8), dtype=np.uint8)
    lib.dsff_dds_alpha_blocks(a_c.ctypes.data_as(_C_U8_P), len(a_c), out.ctypes.data_as(_C_U8_P))
    return out


def _valid_dxt_dims(rgba: bytes | bytearray, width: int, height: int) -> tuple[int, int] | None:
    w, h = int(width), int(height)
    if w <= 0 or h <= 0 or w % 4 != 0 or h % 4 != 0 or w > 0x7FFFFFFF or h > 0x7FFFFFFF:
        return None
    if len(rgba) != w * h * 4:
        return None
    return w, h


def dds_encode_dxt1(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = load()
    if lib is None:
        return None
    dims = _valid_dxt_dims(rgba, width, height)
    if dims is None:
        return None
    w, h = dims
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = np.empty(((w // 4) * (h // 4), 8), dtype=np.uint8)
    lib.dsff_dds_encode_dxt1(src.ctypes.data_as(_C_U8_P), w, h, out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def dds_encode_dxt5(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = load()
    if lib is None:
        return None
    dims = _valid_dxt_dims(rgba, width, height)
    if dims is None:
        return None
    w, h = dims
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = np.empty(((w // 4) * (h // 4), 16), dtype=np.uint8)
    lib.dsff_dds_encode_dxt5(src.ctypes.data_as(_C_U8_P), w, h, out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def body_sky(
    pts: np.ndarray,
    nrm: np.ndarray,
    tri: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
    *,
    threads: int = 1,
) -> np.ndarray | None:
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if hemi_c.ndim != 2 or hemi_c.shape[1] != 3 or len(hemi_c) == 0:
        raise ValueError("hemi must be a non-empty (n_rays, 3) array")
    lib = load()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    if (
        pts_c.ndim != 2
        or pts_c.shape[1] != 3
        or nrm_c.shape != pts_c.shape
        or tri_c.ndim != 3
        or tri_c.shape[1:] != (3, 3)
        or len(hemi_c) > (0x7FFFFFFF // 3)
        or len(tri_c) > (0x7FFFFFFF // 2)
    ):
        return None
    sky = np.empty(len(pts_c), dtype=np.float64)
    if len(pts_c) == 0:
        return sky
    n_threads = max(1, int(threads))
    if n_threads > 1:
        rc = lib.dsff_body_sky_mt(
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            tri_c.ctypes.data_as(_C_DBL_P),
            len(tri_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            n_threads,
            sky.ctypes.data_as(_C_DBL_P),
        )
    else:
        rc = lib.dsff_body_sky(
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            tri_c.ctypes.data_as(_C_DBL_P),
            len(tri_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            sky.ctypes.data_as(_C_DBL_P),
        )
    return sky if rc == 0 else None


def wheel_turn(rays, bounds, triangles):
    lib = load()
    if lib is None or not hasattr(lib, "dsff_wheel_turn"):
        return None
    rays, bounds, triangles = (np.ascontiguousarray(a, dtype=np.float64) for a in (rays, bounds, triangles))
    n = len(triangles)
    if rays.shape != (len(rays), 5) or bounds.shape != (2 * n, 4) or triangles.shape != (n, 4, 6):
        return None
    blocked = np.empty(len(rays), dtype=np.float64)
    rc = lib.dsff_wheel_turn(
        rays.ctypes.data_as(_C_DBL_P),
        len(rays),
        bounds.ctypes.data_as(_C_DBL_P),
        triangles.ctypes.data_as(_C_DBL_P),
        n,
        blocked.ctypes.data_as(_C_DBL_P),
    )
    return blocked if rc == 0 else None


def wheel_rays(
    pts: np.ndarray,
    nrm: np.ndarray,
    tri: np.ndarray,
    hemi: np.ndarray,
    h: float,
    skip_voxels: int,
    block_steps: int,
    sky_side: float,
) -> np.ndarray | None:
    lib = load()
    if lib is None or not hasattr(lib, "dsff_wheel_rays"):
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if (
        pts_c.ndim != 2
        or pts_c.shape[1] != 3
        or nrm_c.shape != pts_c.shape
        or tri_c.ndim != 3
        or tri_c.shape[1:] != (3, 3)
        or hemi_c.ndim != 2
        or hemi_c.shape[1] != 3
        or len(hemi_c) == 0
    ):
        return None
    vis = np.empty((len(pts_c), len(hemi_c)), dtype=np.float64)
    rc = lib.dsff_wheel_rays(
        pts_c.ctypes.data_as(_C_DBL_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        len(pts_c),
        tri_c.ctypes.data_as(_C_DBL_P),
        len(tri_c),
        hemi_c.ctypes.data_as(_C_DBL_P),
        len(hemi_c),
        float(h),
        int(skip_voxels),
        int(block_steps),
        float(sky_side),
        vis.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return vis


def dash_curves_raster(cov: np.ndarray, pts_c: np.ndarray, uv_c: np.ndarray, *, sign: int = 1) -> bool:
    lib = load()
    if lib is None or not cov.flags.c_contiguous or cov.dtype != np.float32:
        return False
    p_c = np.ascontiguousarray(pts_c, dtype=np.float64).reshape(-1, 3, 2)
    u_c = np.ascontiguousarray(uv_c, dtype=np.float64).reshape(-1, 3, 2)
    if sign > 0:
        lib.dsff_dash_curves_raster(
            cov.ctypes.data_as(_C_FLT_P),
            cov.shape[0],
            cov.shape[1],
            p_c.ctypes.data_as(_C_DBL_P),
            u_c.ctypes.data_as(_C_DBL_P),
            len(p_c),
        )
    else:
        lib.dsff_dash_curves_raster_signed(
            cov.ctypes.data_as(_C_FLT_P),
            cov.shape[0],
            cov.shape[1],
            p_c.ctypes.data_as(_C_DBL_P),
            u_c.ctypes.data_as(_C_DBL_P),
            len(p_c),
            int(sign),
        )
    return True


def dash_mesh_dedup(tri_arr, px, py, uv, bounds, *, need_uv: bool):
    lib = load()
    if lib is None:
        return None
    mx0, my0, mx1, my1 = bounds
    tri_c = np.ascontiguousarray(tri_arr, dtype=np.int64).reshape(-1, 3)
    px_c = np.ascontiguousarray(px, dtype=np.float64)
    py_c = np.ascontiguousarray(py, dtype=np.float64)
    uv_c = np.ascontiguousarray(uv, dtype=np.float64).reshape(-1, 2) if need_uv else np.empty((0, 2), np.float64)
    ly_p, lx_p, u_p, v_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        cnt = lib.dsff_dash_mesh_dedup(
            tri_c.ctypes.data_as(_C_I64_P),
            len(tri_c),
            px_c.ctypes.data_as(_C_DBL_P),
            py_c.ctypes.data_as(_C_DBL_P),
            uv_c.ctypes.data_as(_C_DBL_P),
            1 if need_uv else 0,
            int(mx0),
            int(my0),
            int(mx1),
            int(my1),
            ctypes.byref(ly_p),
            ctypes.byref(lx_p),
            ctypes.byref(u_p),
            ctypes.byref(v_p),
        )
        if cnt < 0:
            raise MemoryError("dsff_dash_mesh_dedup allocation failed")
        if cnt == 0:
            return ()
        ly = _take_array(ly_p.value or 0, cnt, np.int32)
        lx = _take_array(lx_p.value or 0, cnt, np.int32)
        u = _take_array(u_p.value or 0, cnt, np.float64) if need_uv else None
        v = _take_array(v_p.value or 0, cnt, np.float64) if need_uv else None
    finally:
        for p in (ly_p, lx_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ly, lx, u, v, mx0, my0


def dash_sample_bilinear(tex: np.ndarray, u: np.ndarray, v: np.ndarray):
    lib = load()
    if (
        lib is None
        or tex.ndim != 3
        or tex.dtype != np.float32
        or tex.shape[0] <= 0
        or tex.shape[1] <= 0
        or u.shape != v.shape
        or u.dtype != v.dtype
        or u.dtype not in (np.float32, np.float64)
    ):
        return None
    tex_c = np.ascontiguousarray(tex, dtype=np.float32)
    h, w, ch = tex_c.shape
    shape = u.shape
    n = int(u.size)
    if u.dtype == np.float32:
        uc = np.ascontiguousarray(u, dtype=np.float32).ravel()
        vc = np.ascontiguousarray(v, dtype=np.float32).ravel()
        out = np.empty((n, ch), dtype=np.float64)
        lib.dsff_dash_sample_bilinear_f32(
            tex_c.ctypes.data_as(_C_FLT_P),
            h,
            w,
            ch,
            uc.ctypes.data_as(_C_FLT_P),
            vc.ctypes.data_as(_C_FLT_P),
            n,
            out.ctypes.data_as(_C_DBL_P),
        )
        return out.reshape(*shape, ch)
    uc = np.ascontiguousarray(u, dtype=np.float64).ravel()
    vc = np.ascontiguousarray(v, dtype=np.float64).ravel()
    out = np.empty((n, ch), dtype=np.float64)
    lib.dsff_dash_sample_bilinear_f64(
        tex_c.ctypes.data_as(_C_FLT_P),
        h,
        w,
        ch,
        uc.ctypes.data_as(_C_DBL_P),
        vc.ctypes.data_as(_C_DBL_P),
        n,
        out.ctypes.data_as(_C_DBL_P),
    )
    return out.reshape(*shape, ch)


def dash_blend(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    src_rgb: np.ndarray,
    src_a: np.ndarray,
    *,
    premul: bool,
) -> bool:
    lib = load()
    if lib is None:
        return False
    if (
        dst_rgb.ndim != 3
        or src_rgb.ndim != 3
        or src_a.ndim != 2
        or dst_rgb.shape != src_rgb.shape
        or dst_rgb.shape[:2] != src_a.shape
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
        or src_rgb.dtype != np.float32
        or src_a.dtype != np.float32
        or dst_rgb.strides[1:] != (12, 4)
        or dst_rgb.strides[0] % 12 != 0
        or src_rgb.strides[1:] != (12, 4)
        or src_rgb.strides[0] % 12 != 0
        or src_a.strides[1] != 4
        or src_a.strides[0] % 4 != 0
    ):
        return False
    if dst_alpha is not None and (
        dst_alpha.shape != src_a.shape
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_rgb.strides[0] // 3
    ):
        return False
    h, w = src_a.shape
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    lib.dsff_dash_blend(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.strides[0] // 12,
        src_rgb.ctypes.data_as(_C_FLT_P),
        src_rgb.strides[0] // 12,
        src_a.ctypes.data_as(_C_FLT_P),
        src_a.strides[0] // 4,
        h,
        w,
        1 if premul else 0,
    )
    return True


def dash_blur(
    p0: np.ndarray,
    k: np.ndarray,
    left_pad: int,
    right_pad: int,
    oh: int,
    ow: int,
) -> np.ndarray | None:
    lib = load()
    if lib is None or p0.shape[2] > 8:
        return None
    p0_c = np.ascontiguousarray(p0, dtype=np.float32)
    k_c = np.ascontiguousarray(k, dtype=np.float32)
    c = p0_c.shape[2] - 1
    out = np.empty((oh, ow, c), dtype=np.float32)
    rc = lib.dsff_dash_blur(
        p0_c.ctypes.data_as(_C_FLT_P),
        p0_c.shape[1],
        c,
        k_c.ctypes.data_as(_C_FLT_P),
        len(k_c),
        int(left_pad),
        int(right_pad),
        int(oh),
        int(ow),
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def dash_tex_sample_sep(img: np.ndarray, tu: np.ndarray, tv: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None or img.ndim != 3 or img.dtype != np.float32:
        return None
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    tu_c = np.ascontiguousarray(tu, dtype=np.float32).ravel()
    tv_c = np.ascontiguousarray(tv, dtype=np.float32).ravel()
    ih, iw, ch = img_c.shape
    nu, nv = len(tu_c), len(tv_c)
    out = np.empty((nv, nu, ch), dtype=np.float32)
    rc = lib.dsff_dash_tex_sample_sep(
        img_c.ctypes.data_as(_C_FLT_P),
        ih,
        iw,
        ch,
        tu_c.ctypes.data_as(_C_FLT_P),
        nu,
        tv_c.ctypes.data_as(_C_FLT_P),
        nv,
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def dash_blend_sparse(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    buf_y0: int,
    buf_x0: int,
    py: np.ndarray,
    px: np.ndarray,
    rgb_val,
    cov_val,
    *,
    empty: bool,
) -> bool:
    lib = load()
    if (
        lib is None
        or dst_rgb.ndim != 3
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.c_contiguous
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
    ):
        return False
    if dst_alpha is not None and (
        dst_alpha.shape != dst_rgb.shape[:2]
        or not dst_alpha.flags.c_contiguous
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
    ):
        return False
    py_c = np.ascontiguousarray(py, dtype=np.int32).ravel()
    px_c = np.ascontiguousarray(px, dtype=np.int32).ravel()
    if len(py_c) != len(px_c):
        return False
    scalar = not isinstance(cov_val, np.ndarray)
    if scalar:
        rgb_c = np.ascontiguousarray(rgb_val, dtype=np.float32).ravel()
        if len(rgb_c) != 3:
            return False
        cov_c = np.array([cov_val], dtype=np.float32)
    else:
        rgb_c = np.ascontiguousarray(rgb_val, dtype=np.float32).reshape(-1, 3)
        cov_c = np.ascontiguousarray(cov_val, dtype=np.float32).ravel()
        if len(rgb_c) != len(py_c) or len(cov_c) != len(py_c):
            return False
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    lib.dsff_dash_blend_sparse(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.shape[0],
        dst_rgb.shape[1],
        int(buf_y0),
        int(buf_x0),
        py_c.ctypes.data_as(_C_I32_P),
        px_c.ctypes.data_as(_C_I32_P),
        rgb_c.ctypes.data_as(_C_FLT_P),
        cov_c.ctypes.data_as(_C_FLT_P),
        len(py_c),
        1 if scalar else 0,
        1 if empty else 0,
    )
    return True


def plates_depth_map(
    v: np.ndarray,
    tri_cls: np.ndarray,
    tri_feat: np.ndarray,
    s0: float,
    y1: float,
    px_size: float,
    width: int,
    height: int,
    depth: np.ndarray,
    cls_out: np.ndarray,
    feat_out: np.ndarray,
    sec_out: np.ndarray,
) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    v_c = np.ascontiguousarray(v, dtype=np.float64).reshape(-1, 3, 3)
    tc_c = np.ascontiguousarray(tri_cls, dtype=np.int8).ravel()
    tf_c = np.ascontiguousarray(tri_feat, dtype=np.int8).ravel()
    wrote = np.zeros(len(v_c), dtype=np.uint8)
    lib.dsff_plates_depth_map(
        v_c.ctypes.data_as(_C_DBL_P),
        tc_c.ctypes.data_as(_C_I8_P),
        tf_c.ctypes.data_as(_C_I8_P),
        len(v_c),
        float(s0),
        float(y1),
        float(px_size),
        int(width),
        int(height),
        depth.ctypes.data_as(_C_DBL_P),
        cls_out.ctypes.data_as(_C_I8_P),
        feat_out.ctypes.data_as(_C_I8_P),
        sec_out.ctypes.data_as(_C_I32_P),
        wrote.ctypes.data_as(_C_U8_P),
    )
    return wrote


def sound_sweep_loop(
    bank_rpm: np.ndarray,
    grid: np.ndarray,
    xf_grid: np.ndarray | None,
    vol_grid: np.ndarray,
    step_grid: np.ndarray,
    src: np.ndarray,
    out: np.ndarray,
) -> bool:
    lib = load()
    if lib is None or not out.flags.c_contiguous or not out.flags.writeable or out.dtype != np.float64:
        return False
    rpm_c = np.ascontiguousarray(bank_rpm, dtype=np.float64).ravel()
    grid_c = np.ascontiguousarray(grid, dtype=np.float64).ravel()
    vol_c = np.ascontiguousarray(vol_grid, dtype=np.float64).ravel()
    step_c = np.ascontiguousarray(step_grid, dtype=np.float64).ravel()
    src_c = np.ascontiguousarray(src, dtype=np.float64).ravel()
    if (
        len(out) != len(rpm_c)
        or len(src_c) == 0
        or len(grid_c) < 2
        or len(vol_c) != len(grid_c)
        or len(step_c) != len(grid_c)
    ):
        return False
    if xf_grid is not None:
        xf_c = np.ascontiguousarray(xf_grid, dtype=np.float64).ravel()
        if len(xf_c) != len(grid_c):
            return False
        xf_p = xf_c.ctypes.data_as(_C_DBL_P)
    else:
        xf_p = ctypes.cast(0, _C_DBL_P)
    rc = lib.dsff_sound_sweep_loop(
        rpm_c.ctypes.data_as(_C_DBL_P),
        len(rpm_c),
        grid_c.ctypes.data_as(_C_DBL_P),
        len(grid_c),
        xf_p,
        vol_c.ctypes.data_as(_C_DBL_P),
        step_c.ctypes.data_as(_C_DBL_P),
        src_c.ctypes.data_as(_C_DBL_P),
        len(src_c),
        out.ctypes.data_as(_C_DBL_P),
    )
    return rc == 0


def trim_fill_views(
    tris: np.ndarray,
    spacing: float,
    inv_px: float,
    axis_vecs,
    view_tuples: list[tuple],
) -> bool:
    lib = load()
    if lib is None:
        return False
    tris_c = np.ascontiguousarray(tris, dtype=np.float64)
    axes_c = np.ascontiguousarray(axis_vecs, dtype=np.float64)
    if (
        tris_c.ndim != 3
        or tris_c.shape[1:] != (3, 3)
        or axes_c.ndim != 2
        or axes_c.shape[1] != 3
        or not (0 < len(axes_c) <= 32)
    ):
        return False
    n_axes = len(axes_c)
    nv = len(view_tuples)
    v_idx = np.empty((nv, 3), dtype=np.int32)
    v_sgn = np.empty((nv, 3), dtype=np.float64)
    v_x0 = np.empty(nv, dtype=np.float64)
    v_y0 = np.empty(nv, dtype=np.float64)
    v_w = np.empty(nv, dtype=np.int32)
    v_h = np.empty(nv, dtype=np.int32)
    buf_ptrs = (_C_DBL_P * nv)()
    for i, (buf, x0, _x1, y0, _y1, w, h, di, sd, ri, sr, ui, su) in enumerate(view_tuples):
        if (
            not (0 <= di < n_axes and 0 <= ri < n_axes and 0 <= ui < n_axes)
            or w <= 0
            or h <= 0
            or not buf.flags.c_contiguous
            or not buf.flags.writeable
            or buf.dtype != np.float64
            or buf.size != int(w) * int(h)
        ):
            return False
        v_idx[i] = (di, ri, ui)
        v_sgn[i] = (sd, sr, su)
        v_x0[i] = x0
        v_y0[i] = y0
        v_w[i] = w
        v_h[i] = h
        buf_ptrs[i] = buf.ctypes.data_as(_C_DBL_P)
    lib.dsff_trim_fill_views(
        tris_c.ctypes.data_as(_C_DBL_P),
        len(tris_c),
        float(spacing),
        float(inv_px),
        len(axes_c),
        axes_c.ctypes.data_as(_C_DBL_P),
        nv,
        v_idx.ctypes.data_as(_C_I32_P),
        v_sgn.ctypes.data_as(_C_DBL_P),
        v_x0.ctypes.data_as(_C_DBL_P),
        v_y0.ctypes.data_as(_C_DBL_P),
        v_w.ctypes.data_as(_C_I32_P),
        v_h.ctypes.data_as(_C_I32_P),
        buf_ptrs,
    )
    return True


def trim_classify_batch(
    every: np.ndarray,
    offsets: np.ndarray,
    alpha_opaque: int,
    art_min_opaque: float,
    art_min_level: float,
    detail_min_level: float,
    detail_min_spread: float,
    grey_min_level: float,
    metal_max_chroma: float,
    metal_max_spread: float,
    metal_max_level: float,
    scale_lut: np.ndarray,
    *,
    is_metal_word: bool,
) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    ev_c = np.ascontiguousarray(every, dtype=np.int16)
    off_c = np.ascontiguousarray(offsets, dtype=np.int64)
    lut_c = np.ascontiguousarray(scale_lut, dtype=np.float64)
    n_tris = len(off_c) - 1
    out = np.empty(n_tris, dtype=np.int8)
    rc = lib.dsff_trim_classify_batch(
        ev_c.ctypes.data_as(_C_I16_P),
        ev_c.shape[1],
        off_c.ctypes.data_as(_C_I64_P),
        n_tris,
        int(alpha_opaque),
        float(art_min_opaque),
        float(art_min_level),
        float(detail_min_level),
        float(detail_min_spread),
        float(grey_min_level),
        1 if is_metal_word else 0,
        float(metal_max_chroma),
        float(metal_max_spread),
        float(metal_max_level),
        lut_c.ctypes.data_as(_C_DBL_P),
        out.ctypes.data_as(_C_I8_P),
    )
    return out if rc == 0 else None


def car_render_fragments(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    width: int,
    height: int,
    *,
    top_left: bool = False,
):
    """Rasterize screen triangles `(T, 3)` into `(k, w, t)` fragments, with optional D3D9 top-left rule."""
    lib = load()
    if lib is None:
        return None
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    kp, wp, tp = _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        total = lib.dsff_car_render_fragments_v2(
            sx_c.ctypes.data_as(_C_DBL_P),
            sy_c.ctypes.data_as(_C_DBL_P),
            sw_c.ctypes.data_as(_C_DBL_P),
            len(sx_c),
            int(width),
            int(height),
            1 if top_left else 0,
            ctypes.byref(kp),
            ctypes.byref(wp),
            ctypes.byref(tp),
        )
        if total < 0:
            raise MemoryError("dsff_car_render_fragments_v2 allocation failed")
        k = _take_array(kp.value or 0, total, np.int64)
        w = _take_array(wp.value or 0, total, np.float32)
        t = _take_array(tp.value or 0, total, np.int64)
    finally:
        for p in (kp, wp, tp):
            if p.value:
                lib.dsff_accel_free(p.value)
    return k, w, t


def car_render_opaque(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    width: int,
    height: int,
    back_bias: float,
    depth: np.ndarray,
    tri: np.ndarray,
    bias_ctx=None,
    int_bias: tuple[float, float] = (0.0, 0.0),
    lens_bias: float = 0.0,
) -> bool:
    lib = load()
    if lib is None or width <= 0 or height <= 0:
        return False
    size = int(width) * int(height)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float32 or depth.size != size:
        return False
    if not tri.flags.c_contiguous or not tri.flags.writeable or tri.dtype != np.int64 or tri.size != size:
        return False
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    ids_c = np.ascontiguousarray(tri_ids, dtype=np.int64).ravel()
    back_c = np.ascontiguousarray(back, dtype=np.uint8).ravel()
    if bias_ctx is not None:
        gw_c = np.ascontiguousarray(bias_ctx[0], dtype=np.float32).ravel()
        lw_c = np.ascontiguousarray(bias_ctx[1], dtype=np.float32).ravel()
        bl_c = np.ascontiguousarray(bias_ctx[2], dtype=np.uint8).ravel()
        gw_p = gw_c.ctypes.data_as(_C_FLT_P)
        lw_p = lw_c.ctypes.data_as(_C_FLT_P)
        bl_p = bl_c.ctypes.data_as(_C_U8_P)
    else:
        gw_p = ctypes.cast(0, _C_FLT_P)
        lw_p = ctypes.cast(0, _C_FLT_P)
        bl_p = ctypes.cast(0, _C_U8_P)
    lib.dsff_car_render_opaque(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        ids_c.ctypes.data_as(_C_I64_P),
        len(ids_c),
        back_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        float(back_bias),
        depth.ctypes.data_as(_C_FLT_P),
        tri.ctypes.data_as(_C_I64_P),
        gw_p,
        lw_p,
        bl_p,
        float(int_bias[0]),
        float(int_bias[1]),
        float(lens_bias),
    )
    return True


def ima_encode_blocks(x: np.ndarray, start: np.ndarray):
    lib = load()
    if lib is None:
        return None
    x_c = np.ascontiguousarray(x, dtype=np.int32).reshape(-1, 64)
    s_c = np.ascontiguousarray(start, dtype=np.int32).ravel()
    n = len(x_c)
    nibs = np.empty((n, 64), dtype=np.int32)
    end_idx = np.empty(n, dtype=np.int64)
    err = np.empty(n, dtype=np.float64)
    lib.dsff_ima_encode_blocks(
        x_c.ctypes.data_as(_C_I32_P),
        s_c.ctypes.data_as(_C_I32_P),
        n,
        nibs.ctypes.data_as(_C_I32_P),
        end_idx.ctypes.data_as(_C_I64_P),
        err.ctypes.data_as(_C_DBL_P),
    )
    return nibs, end_idx, err


def ima_decode_blocks(raw: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    raw_c = np.ascontiguousarray(raw, dtype=np.uint8).reshape(-1, 36)
    n = len(raw_c)
    out = np.empty((n, 64), dtype=np.int64)
    lib.dsff_ima_decode_blocks(raw_c.ctypes.data_as(_C_U8_P), n, out.ctypes.data_as(_C_I64_P))
    return out


def wheel_side_depth_scatter(
    tc: np.ndarray, w: np.ndarray, *, all_in: bool, depth_flat: np.ndarray, needed_flat, params
):
    lib = load()
    if (
        lib is None
        or not depth_flat.flags.c_contiguous
        or not depth_flat.flags.writeable
        or depth_flat.dtype != np.float64
    ):
        return None
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    ng = int(n_grid)
    if ng <= 0 or depth_flat.size != ng * ng:
        return None
    tc_c = (
        tc
        if (tc.dtype == np.float64 and tc.flags.c_contiguous and tc.ndim == 3 and tc.shape[1:] == (3, 3))
        else np.ascontiguousarray(tc, dtype=np.float64).reshape(-1, 3, 3)
    )
    w_c = (
        w
        if (w.dtype == np.float64 and w.flags.c_contiguous and w.ndim == 2 and w.shape[1] == 3)
        else np.ascontiguousarray(w, dtype=np.float64).reshape(-1, 3)
    )
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    if needed_flat is not None:
        if (
            isinstance(needed_flat, np.ndarray)
            and needed_flat.dtype in (np.uint8, np.bool_)
            and needed_flat.flags.c_contiguous
        ):
            nf_c = needed_flat.view(np.uint8).ravel()
        else:
            nf_c = np.ascontiguousarray(needed_flat, dtype=np.uint8).ravel()
        if nf_c.size != ng * ng:
            return None
        nf_p = nf_c.ctypes.data_as(_C_U8_P)
    else:
        nf_p = ctypes.cast(0, _C_U8_P)
    rc = int(
        lib.dsff_wheel_side_depth_scatter(
            tc_c.ctypes.data_as(_C_DBL_P),
            len(tc_c),
            w_c.ctypes.data_as(_C_DBL_P),
            len(w_c),
            1 if all_in else 0,
            nf_p,
            depth_flat.ctypes.data_as(_C_DBL_P),
            ng,
            float(oz),
            float(oy),
            float(inv_cell),
            float(cz),
            float(cy),
            float(r2),
            float(face),
            float(outboard),
            float(lo0),
            float(lo1),
            float(lo2),
            float(hi0),
            float(hi1),
            float(hi2),
        )
    )
    return rc if rc >= 0 else None


def triangles_texels(image: np.ndarray, pts: np.ndarray):
    lib = load()
    if (
        lib is None
        or image.ndim != 3
        or image.dtype.hasobject
        or image.dtype.kind not in ("u", "i", "f", "b")
        or image.shape[0] <= 0
        or image.shape[1] <= 0
    ):
        return None
    img_c = np.ascontiguousarray(image)
    h, w, ch = img_c.shape
    elem_bytes = ch * img_c.dtype.itemsize
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3, 2)
    n = len(pts_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    out_p = _C_VOID_P()
    try:
        total = lib.dsff_triangles_texels(
            img_c.ctypes.data_as(_C_U8_P),
            h,
            w,
            elem_bytes,
            pts_c.ctypes.data_as(_C_DBL_P),
            n,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(out_p),
        )
        if total < 0:
            raise MemoryError("dsff_triangles_texels allocation failed")
        raw = _take_array(out_p.value or 0, total * ch, img_c.dtype).reshape(total, ch)
    finally:
        if out_p.value:
            lib.dsff_accel_free(out_p.value)
    return raw, offsets.astype(np.intp, copy=False)


def single_link(points, gap: float) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 3)
    n = len(pts_c)
    roots = np.empty(n, dtype=np.int32)
    rc = lib.dsff_single_link(pts_c.ctypes.data_as(_C_DBL_P), n, float(gap), roots.ctypes.data_as(_C_I32_P))
    return roots if rc == 0 else None


def plates_rest(
    d: np.ndarray,
    y: np.ndarray,
    s: np.ndarray,
    t_vals: np.ndarray,
    abs_t: np.ndarray,
    b_vals: np.ndarray,
    opening: float,
):
    lib = load()
    if lib is None or not len(d):
        return None
    d_c = np.ascontiguousarray(d, dtype=np.float64).ravel()
    y_c = np.ascontiguousarray(y, dtype=np.float64).ravel()
    s_c = np.ascontiguousarray(s, dtype=np.float64).ravel()
    tv_c = np.ascontiguousarray(t_vals, dtype=np.float64).ravel()
    at_c = np.ascontiguousarray(abs_t, dtype=np.float64).ravel()
    bv_c = np.ascontiguousarray(b_vals, dtype=np.float64).ravel()
    best_ti = _C_I32(0)
    best_bi = _C_I32(0)
    lo_best = _C_DBL(0.0)
    gaps = np.empty(len(d_c), dtype=np.float64)
    rc = lib.dsff_plates_rest(
        d_c.ctypes.data_as(_C_DBL_P),
        y_c.ctypes.data_as(_C_DBL_P),
        s_c.ctypes.data_as(_C_DBL_P),
        len(d_c),
        tv_c.ctypes.data_as(_C_DBL_P),
        at_c.ctypes.data_as(_C_DBL_P),
        len(tv_c),
        bv_c.ctypes.data_as(_C_DBL_P),
        len(bv_c),
        float(opening),
        ctypes.byref(best_ti),
        ctypes.byref(best_bi),
        ctypes.byref(lo_best),
        gaps.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return int(best_ti.value), int(best_bi.value), float(lo_best.value), gaps


def cutout_tri(
    alpha_pass: np.ndarray,
    pts,
    tolerance: float,
    cut_min_hidden: float,
    cut_min_texels: int,
    mask_margin: float,
):
    lib = load()
    if lib is None:
        return None
    if alpha_pass.dtype == np.bool_ and alpha_pass.flags.c_contiguous:
        ap_c = alpha_pass.view(np.uint8)
    elif alpha_pass.dtype == np.uint8 and alpha_pass.flags.c_contiguous:
        ap_c = alpha_pass
    else:
        ap_c = np.ascontiguousarray(alpha_pass, dtype=np.uint8)
    h, w = ap_c.shape
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).ravel()
    inside = _C_I32(0)
    passed = _C_I32(0)
    fallback = _C_I32(0)
    tris_p = _C_VOID_P()
    try:
        n_tris = lib.dsff_cutout_tri(
            ap_c.ctypes.data_as(_C_U8_P),
            w,
            h,
            pts_c.ctypes.data_as(_C_DBL_P),
            float(tolerance),
            float(cut_min_hidden),
            int(cut_min_texels),
            float(mask_margin),
            ctypes.byref(inside),
            ctypes.byref(passed),
            ctypes.byref(fallback),
            ctypes.byref(tris_p),
        )
        if n_tris == -2:
            return None
        if n_tris < 0:
            raise MemoryError("dsff_cutout_tri allocation failed")
        tris = _take_array(tris_p.value or 0, n_tris * 6, np.float64).reshape(n_tris, 3, 2)
    finally:
        if tris_p.value:
            lib.dsff_accel_free(tris_p.value)
    return int(inside.value), int(passed.value), bool(fallback.value), tris


def glass_filled_and_rim(c_ci: np.ndarray, c_cj: np.ndarray, s0: float, t0: float, cell: float):
    lib = load()
    if lib is None:
        return None
    ci_c = np.ascontiguousarray(c_ci, dtype=np.int32).ravel()
    cj_c = np.ascontiguousarray(c_cj, dtype=np.int32).ravel()
    if len(ci_c) != len(cj_c):
        return None
    ni = _C_I32(0)
    nj = _C_I32(0)
    f_p = _C_VOID_P()
    r_p = _C_VOID_P()
    try:
        n_rim = lib.dsff_glass_filled_and_rim(
            ci_c.ctypes.data_as(_C_I32_P),
            cj_c.ctypes.data_as(_C_I32_P),
            len(ci_c),
            float(s0),
            float(t0),
            float(cell),
            ctypes.byref(ni),
            ctypes.byref(nj),
            ctypes.byref(f_p),
            ctypes.byref(r_p),
        )
        if n_rim == -2:
            return None
        if n_rim < 0:
            raise MemoryError("dsff_glass_filled_and_rim allocation failed")
        fh, fw = int(ni.value) + 1, int(nj.value) + 1
        filled_2d = _take_array(f_p.value or 0, fh * fw, np.uint8).reshape(fh, fw)
        rim = _take_array(r_p.value or 0, n_rim * 4, np.float64).reshape(n_rim, 4)
    finally:
        if f_p.value:
            lib.dsff_accel_free(f_p.value)
        if r_p.value:
            lib.dsff_accel_free(r_p.value)
    return filled_2d, rim


def glass_pane_past_batch(
    tri_q: np.ndarray,
    gw: int,
    gh: int,
    t_starts: np.ndarray,
    t_ends: np.ndarray,
    t_tris: np.ndarray,
    t_ci: np.ndarray,
    t_cj: np.ndarray,
    t_flat: np.ndarray,
    filled_2d: np.ndarray,
    s0: float,
    t0: float,
    cell: float,
    qpts: np.ndarray,
) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    tq_c = np.ascontiguousarray(tri_q, dtype=np.float64).reshape(-1, 3, 2)
    ts_c = np.ascontiguousarray(t_starts, dtype=np.int32).ravel()
    te_c = np.ascontiguousarray(t_ends, dtype=np.int32).ravel()
    tt_c = np.ascontiguousarray(t_tris, dtype=np.int32).ravel()
    tci_c = np.ascontiguousarray(t_ci, dtype=np.int32).ravel()
    tcj_c = np.ascontiguousarray(t_cj, dtype=np.int32).ravel()
    tf_c = np.ascontiguousarray(t_flat, dtype=np.int32).ravel()
    f2d_c = np.ascontiguousarray(filled_2d, dtype=np.uint8)
    qp_c = np.ascontiguousarray(qpts, dtype=np.float64).reshape(-1, 2)
    out = np.empty(len(qp_c), dtype=np.float64)
    rc = lib.dsff_glass_pane_past_batch(
        tq_c.ctypes.data_as(_C_DBL_P),
        len(tq_c),
        int(gw),
        int(gh),
        ts_c.ctypes.data_as(_C_I32_P),
        te_c.ctypes.data_as(_C_I32_P),
        tt_c.ctypes.data_as(_C_I32_P),
        tci_c.ctypes.data_as(_C_I32_P),
        tcj_c.ctypes.data_as(_C_I32_P),
        tf_c.ctypes.data_as(_C_I32_P),
        len(tf_c),
        f2d_c.ctypes.data_as(_C_U8_P),
        f2d_c.shape[0],
        f2d_c.shape[1],
        float(s0),
        float(t0),
        float(cell),
        qp_c.ctypes.data_as(_C_DBL_P),
        len(qp_c),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def glass_pane_lift_batch(
    tri_q: np.ndarray,
    tri_pts: np.ndarray,
    tri_nrm: np.ndarray,
    outward,
    gw: int,
    gh: int,
    c_starts: np.ndarray,
    c_ends: np.ndarray,
    c_tris: np.ndarray,
    c_ci: np.ndarray,
    c_cj: np.ndarray,
    c_flat: np.ndarray,
    s0: float,
    t0: float,
    cell: float,
    lift: float,
    qpts: np.ndarray,
):
    lib = load()
    if lib is None:
        return None
    tq_c = np.ascontiguousarray(tri_q, dtype=np.float64).reshape(-1, 3, 2)
    tp_c = np.ascontiguousarray(tri_pts, dtype=np.float64).reshape(-1, 3, 3)
    tn_c = np.ascontiguousarray(tri_nrm, dtype=np.float64).reshape(-1, 3, 3)
    out_c = np.ascontiguousarray(outward, dtype=np.float64).ravel()
    cs_c = np.ascontiguousarray(c_starts, dtype=np.int32).ravel()
    ce_c = np.ascontiguousarray(c_ends, dtype=np.int32).ravel()
    ct_c = np.ascontiguousarray(c_tris, dtype=np.int32).ravel()
    cci_c = np.ascontiguousarray(c_ci, dtype=np.int32).ravel()
    ccj_c = np.ascontiguousarray(c_cj, dtype=np.int32).ravel()
    cf_c = np.ascontiguousarray(c_flat, dtype=np.int32).ravel()
    qp_c = np.ascontiguousarray(qpts, dtype=np.float64).reshape(-1, 2)
    nq = len(qp_c)
    ok_out = np.empty(nq, dtype=np.uint8)
    pos_out = np.empty((nq, 3), dtype=np.float64)
    nrm_out = np.empty((nq, 3), dtype=np.float64)
    rc = lib.dsff_glass_pane_lift_batch(
        tq_c.ctypes.data_as(_C_DBL_P),
        tp_c.ctypes.data_as(_C_DBL_P),
        tn_c.ctypes.data_as(_C_DBL_P),
        len(tq_c),
        out_c.ctypes.data_as(_C_DBL_P),
        int(gw),
        int(gh),
        cs_c.ctypes.data_as(_C_I32_P),
        ce_c.ctypes.data_as(_C_I32_P),
        ct_c.ctypes.data_as(_C_I32_P),
        cci_c.ctypes.data_as(_C_I32_P),
        ccj_c.ctypes.data_as(_C_I32_P),
        cf_c.ctypes.data_as(_C_I32_P),
        len(cf_c),
        float(s0),
        float(t0),
        float(cell),
        float(lift),
        qp_c.ctypes.data_as(_C_DBL_P),
        nq,
        ok_out.ctypes.data_as(_C_U8_P),
        pos_out.ctypes.data_as(_C_DBL_P),
        nrm_out.ctypes.data_as(_C_DBL_P),
    )
    return (ok_out, pos_out, nrm_out) if rc == 0 else None


def glass_fin_heights(tris, outward, piece_step: float) -> np.ndarray | None:
    lib = load()
    if lib is None or not len(tris):
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    o_c = np.ascontiguousarray(outward, dtype=np.float64).ravel()
    out = np.empty((len(t_c), 3), dtype=np.float64)
    rc = lib.dsff_glass_fin_heights(
        t_c.ctypes.data_as(_C_DBL_P),
        len(t_c),
        o_c.ctypes.data_as(_C_DBL_P),
        float(piece_step),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def dash_quad_blend_sep(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    img: np.ndarray,
    tu: np.ndarray,
    tv: np.ndarray,
    col3: np.ndarray,
    op_a: float,
) -> tuple[int, int] | None:
    lib = load()
    if lib is None or img.ndim != 3 or img.shape[2] != 4 or img.dtype != np.float32:
        return None
    if (
        dst_rgb.ndim != 3
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
        or dst_rgb.strides[1:] != (12, 4)
        or dst_rgb.strides[0] % 12 != 0
    ):
        return None
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    tu_c = np.ascontiguousarray(tu, dtype=np.float32).ravel()
    tv_c = np.ascontiguousarray(tv, dtype=np.float32).ravel()
    if dst_rgb.shape[:2] != (len(tv_c), len(tu_c)):
        return None
    if dst_alpha is not None and (
        dst_alpha.shape != (len(tv_c), len(tu_c))
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_rgb.strides[0] // 3
    ):
        return None
    hy0 = _C_I32(0)
    hy1 = _C_I32(0)
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    rc = lib.dsff_dash_quad_blend_sep(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.strides[0] // 12,
        img_c.ctypes.data_as(_C_FLT_P),
        img_c.shape[0],
        img_c.shape[1],
        tu_c.ctypes.data_as(_C_FLT_P),
        len(tu_c),
        tv_c.ctypes.data_as(_C_FLT_P),
        len(tv_c),
        float(col3[0]),
        float(col3[1]),
        float(col3[2]),
        float(op_a),
        ctypes.byref(hy0),
        ctypes.byref(hy1),
    )
    return (int(hy0.value), int(hy1.value)) if rc == 0 else None


def dash_shade_mesh(
    ly: np.ndarray,
    lx: np.ndarray,
    u: np.ndarray,
    v: np.ndarray,
    mx0: int,
    my0: int,
    tex,
    col3: np.ndarray,
    op_a: float,
):
    lib = load()
    if lib is None:
        return None
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        has_xf = 1
    else:
        img = tex
        pu = pv = su = sv = 0.0
        has_xf = 0
    if img.ndim != 3 or img.shape[2] != 4 or img.dtype != np.float32:
        return None
    ly_c = np.ascontiguousarray(ly, dtype=np.int32).ravel()
    lx_c = np.ascontiguousarray(lx, dtype=np.int32).ravel()
    u_c = np.ascontiguousarray(u, dtype=np.float64).ravel()
    v_c = np.ascontiguousarray(v, dtype=np.float64).ravel()
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    py_p, px_p, rgb_p, cov_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        cnt = lib.dsff_dash_shade_mesh(
            ly_c.ctypes.data_as(_C_I32_P),
            lx_c.ctypes.data_as(_C_I32_P),
            u_c.ctypes.data_as(_C_DBL_P),
            v_c.ctypes.data_as(_C_DBL_P),
            len(ly_c),
            int(mx0),
            int(my0),
            img_c.ctypes.data_as(_C_FLT_P),
            img_c.shape[0],
            img_c.shape[1],
            has_xf,
            float(pu),
            float(pv),
            float(su),
            float(sv),
            float(col3[0]),
            float(col3[1]),
            float(col3[2]),
            float(op_a),
            ctypes.byref(py_p),
            ctypes.byref(px_p),
            ctypes.byref(rgb_p),
            ctypes.byref(cov_p),
        )
        if cnt < 0:
            raise MemoryError("dsff_dash_shade_mesh allocation failed")
        if cnt == 0:
            return ()
        py = _take_array(py_p.value or 0, cnt, np.int32)
        px = _take_array(px_p.value or 0, cnt, np.int32)
        rgb = _take_array(rgb_p.value or 0, cnt * 3, np.float32).reshape(cnt, 3)
        cov = _take_array(cov_p.value or 0, cnt, np.float32)
    finally:
        for p in (py_p, px_p, rgb_p, cov_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ("sparse", py, px, rgb, cov)


def dash_rgb_to_u8(src: np.ndarray, dst: np.ndarray | None = None) -> np.ndarray | None:
    lib = load()
    if (
        lib is None
        or src.ndim != 3
        or src.shape[2] != 3
        or src.dtype != np.float32
        or src.strides[1:] != (12, 4)
        or src.strides[0] % 12 != 0
    ):
        return None
    h, w = src.shape[:2]
    if dst is None:
        dst = np.empty((h, w, 3), dtype=np.uint8)
    elif (
        dst.shape != (h, w, 3)
        or not dst.flags.writeable
        or dst.dtype != np.uint8
        or dst.strides[1:] != (3, 1)
        or dst.strides[0] % 3 != 0
    ):
        return None
    lib.dsff_dash_rgb_to_u8(
        src.ctypes.data_as(_C_FLT_P),
        src.strides[0] // 12,
        dst.ctypes.data_as(_C_U8_P),
        dst.strides[0] // 3,
        h,
        w,
    )
    return dst


def dash_write_image_ss2(src: np.ndarray, dst: np.ndarray) -> bool:
    lib = load()
    if (
        lib is None
        or src.ndim != 3
        or src.shape[2] != 3
        or src.dtype != np.float32
        or src.strides[1:] != (12, 4)
        or src.strides[0] % 12 != 0
        or dst.ndim != 3
        or dst.shape[2] != 3
        or not dst.flags.writeable
        or dst.dtype != np.uint8
        or dst.strides[1:] != (3, 1)
        or dst.strides[0] % 3 != 0
    ):
        return False
    out_h, out_w = dst.shape[:2]
    if src.shape[0] < out_h * 2 or src.shape[1] < out_w * 2:
        return False
    lib.dsff_dash_write_image_ss2(
        src.ctypes.data_as(_C_FLT_P),
        src.strides[0] // 12,
        dst.ctypes.data_as(_C_U8_P),
        dst.strides[0] // 3,
        out_h,
        out_w,
    )
    return True


def dash_rpm_diff(
    k: int,
    changes: int,
    thresh: int,
    inv255: float,
    crop: np.ndarray,
    prev: np.ndarray,
    base: np.ndarray,
    cur: np.ndarray,
    ev_step: np.ndarray,
    ev_col: np.ndarray,
    count: np.ndarray,
    flicker: np.ndarray,
    ov_flags: np.ndarray,
) -> int | None:
    lib = load()
    if lib is None or changes <= 0:
        return None
    if count.ndim != 2:
        return None
    bh, bw = count.shape
    if (
        crop.shape != (bh, bw, 3)
        or prev.shape != (bh, bw, 3)
        or base.shape != (bh, bw, 3)
        or cur.shape != (bh, bw, 3)
        or ev_step.shape != (changes, bh, bw)
        or ev_col.shape != (changes, bh, bw, 3)
        or flicker.shape != (bh, bw)
        or ov_flags.shape != (bh, bw)
        or crop.dtype != np.uint8
        or prev.dtype != np.uint8
        or base.dtype != np.uint8
        or cur.dtype != np.uint8
        or ev_step.dtype != np.int32
        or ev_col.dtype != np.float32
        or count.dtype != np.int32
        or flicker.dtype != np.bool_
        or ov_flags.dtype != np.uint8
        or not (
            crop.flags.c_contiguous
            and prev.flags.c_contiguous
            and base.flags.c_contiguous
            and cur.flags.c_contiguous
            and cur.flags.writeable
            and ev_step.flags.c_contiguous
            and ev_step.flags.writeable
            and ev_col.flags.c_contiguous
            and ev_col.flags.writeable
            and count.flags.c_contiguous
            and count.flags.writeable
            and flicker.flags.c_contiguous
            and flicker.flags.writeable
            and ov_flags.flags.c_contiguous
            and ov_flags.flags.writeable
        )
    ):
        return None
    n = int(count.size)
    flk_u8 = flicker.view(np.uint8)
    return int(
        lib.dsff_dash_rpm_diff(
            int(k),
            n,
            int(changes),
            int(thresh),
            float(inv255),
            crop.ctypes.data_as(_C_U8_P),
            prev.ctypes.data_as(_C_U8_P),
            base.ctypes.data_as(_C_U8_P),
            cur.ctypes.data_as(_C_U8_P),
            ev_step.ctypes.data_as(_C_I32_P),
            ev_col.ctypes.data_as(_C_FLT_P),
            count.ctypes.data_as(_C_I32_P),
            flk_u8.ctypes.data_as(_C_U8_P),
            ov_flags.ctypes.data_as(_C_U8_P),
        )
    )


def car_render_project(
    pos: np.ndarray,
    nrm: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
):
    lib = load()
    if lib is None or pos.dtype != np.float32 or nrm.dtype != np.float32:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32).reshape(-1, 3, 3)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float32).reshape(-1, 3, 3)
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    nt = len(pos_c)
    sx = np.empty((nt, 3), dtype=np.float64)
    sy = np.empty((nt, 3), dtype=np.float64)
    sw = np.empty((nt, 3), dtype=np.float64)
    ok = np.empty(nt, dtype=np.uint8)
    back = np.empty(nt, dtype=np.uint8)
    lib.dsff_car_render_project(
        pos_c.ctypes.data_as(_C_FLT_P),
        nrm_c.ctypes.data_as(_C_FLT_P),
        nt,
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        sx.ctypes.data_as(_C_DBL_P),
        sy.ctypes.data_as(_C_DBL_P),
        sw.ctypes.data_as(_C_DBL_P),
        ok.ctypes.data_as(_C_U8_P),
        back.ctypes.data_as(_C_U8_P),
    )
    return sx, sy, sw, ok.view(np.bool_), back.view(np.bool_)


def car_render_surface(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    ao: np.ndarray,
    k: np.ndarray,
    tri: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
):
    lib = load()
    if lib is None or nrm.dtype != np.float32 or uv.dtype != np.float32 or ao.dtype != np.float32:
        return None
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float32).reshape(-1, 3, 3)
    uv_c = np.ascontiguousarray(uv, dtype=np.float32).reshape(-1, 3, 2)
    ao_c = np.ascontiguousarray(ao, dtype=np.float32).reshape(-1, 3)
    k_c = np.ascontiguousarray(k, dtype=np.int64).ravel()
    tri_c = np.ascontiguousarray(tri, dtype=np.int64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    n = len(k_c)
    n_out = np.empty((n, 3), dtype=np.float64)
    uv_out = np.empty((n, 2), dtype=np.float64)
    ao_out = np.empty(n, dtype=np.float64)
    ray_out = np.empty((n, 3), dtype=np.float64)
    lib.dsff_car_render_surface(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        nrm_c.ctypes.data_as(_C_FLT_P),
        uv_c.ctypes.data_as(_C_FLT_P),
        ao_c.ctypes.data_as(_C_FLT_P),
        k_c.ctypes.data_as(_C_I64_P),
        tri_c.ctypes.data_as(_C_I64_P),
        n,
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        n_out.ctypes.data_as(_C_DBL_P),
        uv_out.ctypes.data_as(_C_DBL_P),
        ao_out.ctypes.data_as(_C_DBL_P),
        ray_out.ctypes.data_as(_C_DBL_P),
    )
    return n_out, uv_out, ao_out, ray_out


def car_render_shadow(
    k: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
    ground: float,
    cx: float,
    cz: float,
    hx: float,
    hz: float,
    soft: float,
    shadow_alpha: float,
) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    k_c = np.ascontiguousarray(k, dtype=np.int64).ravel()
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    out = np.empty(len(k_c), dtype=np.float64)
    lib.dsff_car_render_shadow(
        k_c.ctypes.data_as(_C_I64_P),
        len(k_c),
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        float(ground),
        float(cx),
        float(cz),
        float(hx),
        float(hz),
        float(soft),
        float(shadow_alpha),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out


def dds_decode_rgba(blocks: bytes, width: int, height: int, *, is_dxt5: bool) -> bytearray | None:
    lib = load()
    if lib is None or width <= 0 or height <= 0:
        return None
    bw, bh = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    need = bw * bh * (16 if is_dxt5 else 8)
    if len(blocks) < need:
        return None
    blk_c = np.frombuffer(blocks, dtype=np.uint8, count=need)
    if not blk_c.flags.c_contiguous:
        blk_c = np.ascontiguousarray(blk_c)
    out = bytearray(width * height * 4)
    dst = np.frombuffer(out, dtype=np.uint8)
    lib.dsff_dds_decode_rgba(
        blk_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        1 if is_dxt5 else 0,
        dst.ctypes.data_as(_C_U8_P),
    )
    return out


def wheel_face_raster(
    tris: np.ndarray,
    centre: tuple[float, float],
    radii: np.ndarray,
    cos_a: np.ndarray,
    sin_a: np.ndarray,
    edge_eps: float,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = load()
    if lib is None:
        return None
    tris_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    radii_c = np.ascontiguousarray(radii, dtype=np.float64).reshape(-1)
    cos_c = np.ascontiguousarray(cos_a, dtype=np.float64).reshape(-1)
    sin_c = np.ascontiguousarray(sin_a, dtype=np.float64).reshape(-1)
    angles = len(cos_c)
    if angles <= 0 or len(sin_c) != angles:
        return None
    n_radii = len(radii_c)
    index = np.empty((n_radii, angles), dtype=np.int64)
    weights = np.empty((n_radii, angles, 3), dtype=np.float64)
    rc = lib.dsff_wheel_face_raster(
        tris_c.ctypes.data_as(_C_DBL_P),
        len(tris_c),
        float(centre[0]),
        float(centre[1]),
        radii_c.ctypes.data_as(_C_DBL_P),
        n_radii,
        cos_c.ctypes.data_as(_C_DBL_P),
        sin_c.ctypes.data_as(_C_DBL_P),
        angles,
        float(edge_eps),
        index.ctypes.data_as(_C_I64_P),
        weights.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return index, weights


def grid_nearest(
    pts: np.ndarray,
    grid_meta: tuple,
    queries: np.ndarray,
    k: int,
    cell: float,
    slack: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    lib = load()
    if lib is None:
        return None
    lo, size, ckeys_s, codes_s, cstart_s, ccount_s, corder = grid_meta
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(-1, 3)
    n_pts, n_q = len(pts_c), len(q_c)
    if n_pts <= 0 or n_q <= 0 or k <= 0:
        return None
    want = min(int(k), n_pts)
    if want + 8 > 128 and n_pts > 128:
        return None
    ck_c = np.ascontiguousarray(ckeys_s, dtype=np.int64).reshape(-1, 3)
    co_c = np.ascontiguousarray(codes_s, dtype=np.int64).ravel()
    cs_c = np.ascontiguousarray(cstart_s, dtype=np.int64).ravel()
    cc_c = np.ascontiguousarray(ccount_s, dtype=np.int64).ravel()
    ord_c = np.ascontiguousarray(corder, dtype=np.int64).ravel()
    out_d = np.empty((n_q, want), dtype=np.float64)
    out_i = np.empty((n_q, want), dtype=np.int64)
    out_c = np.empty(n_q, dtype=np.int64)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_grid_nearest(
        pts_c.ctypes.data_as(_C_DBL_P),
        n_pts,
        float(cell),
        float(slack),
        int(lo[0]),
        int(lo[1]),
        int(lo[2]),
        int(size[0]),
        int(size[1]),
        int(size[2]),
        ck_c.ctypes.data_as(_C_I64_P),
        co_c.ctypes.data_as(_C_I64_P),
        cs_c.ctypes.data_as(_C_I64_P),
        cc_c.ctypes.data_as(_C_I64_P),
        len(co_c),
        ord_c.ctypes.data_as(_C_I64_P),
        q_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        out_d.ctypes.data_as(_C_DBL_P),
        out_i.ctypes.data_as(_C_I64_P),
        out_c.ctypes.data_as(_C_I64_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_d, out_i, out_c, out_slow


def uv1_lookup(
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    tri_idx: np.ndarray,
    lens: np.ndarray,
    facing_weight: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    lib = load()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, tuvs_p = tri_data
    n_tris = len(corners_p)
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    ti_c = np.ascontiguousarray(tri_idx, dtype=np.int64).ravel()
    len_c = np.ascontiguousarray(lens, dtype=np.int64).ravel()
    n_q = len(q_c)
    if n_q <= 0 or n_tris <= 0 or len(has_c) != n_q or len(nrm_c) != n_q or len(len_c) != n_q:
        return None
    out_u = np.empty(n_q, dtype=np.float64)
    out_v = np.empty(n_q, dtype=np.float64)
    out_tri = np.empty(n_q, dtype=np.int64)
    out_bad = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_uv1_lookup(
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        tuvs_p.ctypes.data_as(_C_DBL_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        ti_c.ctypes.data_as(_C_I64_P),
        len_c.ctypes.data_as(_C_I64_P),
        n_q,
        float(facing_weight),
        out_u.ctypes.data_as(_C_DBL_P),
        out_v.ctypes.data_as(_C_DBL_P),
        out_tri.ctypes.data_as(_C_I64_P),
        out_bad.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_u, out_v, out_tri, out_bad


def damage_votes(
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    cell: float,
    facing_weight: float,
    reach: float | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = load()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, lo_p, hi_p, rank_p, pair_p = tri_data
    n_tris = len(corners_p)
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    if n_q <= 0 or n_tris <= 0:
        return None
    out_pair = np.empty(n_q, dtype=np.int32)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_damage_votes(
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        lo_p.ctypes.data_as(_C_I64_P),
        hi_p.ctypes.data_as(_C_I64_P),
        rank_p.ctypes.data_as(_C_I32_P),
        pair_p.ctypes.data_as(_C_I32_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        float(cell),
        float(facing_weight),
        1 if reach is not None else 0,
        float(reach) if reach is not None else 0.0,
        out_pair.ctypes.data_as(_C_I32_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_pair, out_slow


def border_motion(pts: np.ndarray, pair_ids: np.ndarray, seam_border: float) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    pids_c = np.ascontiguousarray(pair_ids, dtype=np.int32).ravel()
    n_pts = len(pts_c)
    if n_pts == 0:
        return np.empty(0, dtype=np.int32)
    out = np.empty(n_pts, dtype=np.int32)
    rc = lib.dsff_border_motion(
        pts_c.ctypes.data_as(_C_DBL_P),
        pids_c.ctypes.data_as(_C_I32_P),
        n_pts,
        float(seam_border),
        out.ctypes.data_as(_C_I32_P),
    )
    if rc != 0:
        return None
    return out


def lzx_decompress(
    data: bytes | bytearray | memoryview,
    size: int,
    window_bits: int = 17,
) -> tuple[int, bytes | int] | None:
    lib = load()
    if lib is None or size < 0:
        return None
    src_arr = np.frombuffer(data, dtype=np.uint8)
    src_len = int(src_arr.size)
    if src_len > 0 and not src_arr.flags.c_contiguous:
        src_arr = np.ascontiguousarray(src_arr)
    src_ptr = src_arr.ctypes.data_as(_C_U8_P) if src_len > 0 else _C_U8_P()
    out = bytearray(size)
    dst_arr = np.frombuffer(out, dtype=np.uint8)
    dst_ptr = dst_arr.ctypes.data_as(_C_U8_P) if size > 0 else _C_U8_P()
    written = _C_I64(0)
    rc = int(
        lib.dsff_lzx_decompress(
            src_ptr,
            src_len,
            dst_ptr,
            int(size),
            int(window_bits),
            ctypes.byref(written),
        )
    )
    if rc == 0:
        return 0, bytes(out)
    return rc, int(written.value)


def harmonic_fill(padded: np.ndarray, known: np.ndarray, max_iters: int, omega: float, tol: float) -> bool:
    lib = load()
    if lib is None:
        return False
    if padded.dtype != np.float64 or not padded.flags.c_contiguous:
        return False
    h, w = known.shape
    if padded.shape != (h + 2, w + 2, 3):
        return False
    known_c = np.ascontiguousarray(known, dtype=np.uint8)
    rc = lib.dsff_harmonic_fill(
        padded.ctypes.data_as(_C_DBL_P),
        known_c.ctypes.data_as(_C_U8_P),
        int(h),
        int(w),
        int(max_iters),
        float(omega),
        float(tol),
    )
    return rc == 0


def backdrop_median(
    pictures: np.ndarray,
    masks: np.ndarray,
    panel: tuple[int, int, int, int],
    min_obs: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = load()
    if lib is None:
        return None
    n, h, w, ch = pictures.shape
    if ch != 4 or masks.shape != (n, h, w):
        return None
    x0, y0, x1, y1 = panel
    if x0 < 0 or y0 < 0 or x1 < x0 or y1 < y0 or x1 > w or y1 > h or min_obs < 1:
        return None
    pics_c = np.ascontiguousarray(pictures, dtype=np.uint8)
    masks_c = np.ascontiguousarray(masks, dtype=np.uint8)
    med = np.empty((y1 - y0, x1 - x0, 3), dtype=np.uint8)
    cov = np.empty((y1 - y0, x1 - x0), dtype=np.uint8)
    rc = lib.dsff_backdrop_median(
        pics_c.ctypes.data_as(_C_U8_P),
        masks_c.ctypes.data_as(_C_U8_P),
        int(n),
        int(h),
        int(w),
        int(x0),
        int(y0),
        int(x1),
        int(y1),
        int(min_obs),
        med.ctypes.data_as(_C_U8_P),
        cov.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return med, cov


def match_glyph(
    picture: np.ndarray,
    glyph: np.ndarray,
    region: tuple[int, int, int, int],
) -> tuple[float, int, int] | None:
    lib = load()
    if lib is None:
        return None
    if picture.ndim != 3 or picture.shape[2] != 4 or glyph.ndim != 3 or glyph.shape[2] != 4:
        return None
    pic_h, pic_w = picture.shape[:2]
    gh, gw = glyph.shape[:2]
    x0, y0, x1, y1 = region
    pic_c = np.ascontiguousarray(picture, dtype=np.uint8)
    gl_c = np.ascontiguousarray(glyph, dtype=np.uint8)
    err = _C_DBL(0.0)
    mx = _C_I32(0)
    my = _C_I32(0)
    rc = lib.dsff_match_glyph(
        pic_c.ctypes.data_as(_C_U8_P),
        int(pic_h),
        int(pic_w),
        gl_c.ctypes.data_as(_C_U8_P),
        int(gh),
        int(gw),
        int(x0),
        int(y0),
        int(x1),
        int(y1),
        ctypes.byref(err),
        ctypes.byref(mx),
        ctypes.byref(my),
    )
    if rc != 0:
        return None
    return float(err.value), int(mx.value), int(my.value)


class BodySkyBvh:
    """Opaque persistent BVH4 handle for repeated `body_sky` and `ray_hits_bvh` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int) -> None:
        self._lib = lib
        self._handle = handle

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native BVH handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_body_sky_bvh_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> BodySkyBvh:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def query(
        self,
        pts: np.ndarray,
        nrm: np.ndarray,
        hemi: np.ndarray,
        normal_eps: float,
        *,
        threads: int = 1,
    ) -> np.ndarray | None:
        """Compute single-sided cosine-weighted sky visibility against this BVH."""
        return body_sky_bvh_query(self, pts, nrm, hemi, normal_eps, threads=threads)

    def ray_hits(
        self,
        origins: np.ndarray,
        dirs: np.ndarray,
        *,
        t_min: float = 0.0,
        t_max: np.ndarray | float | None = None,
        two_sided: bool = True,
        compensated_dot: bool = False,
        inclusive_max: bool = False,
    ) -> np.ndarray | None:
        """Batch ray-any-hit query against this BVH (exact double-precision Moller-Trumbore)."""
        return ray_hits_bvh(
            self,
            origins,
            dirs,
            t_min=t_min,
            t_max=t_max,
            two_sided=two_sided,
            compensated_dot=compensated_dot,
            inclusive_max=inclusive_max,
        )


def body_sky_bvh_create(tri: np.ndarray) -> BodySkyBvh | None:
    """Build a persistent native BVH4 over triangles `(N, 3, 3)` float64."""
    lib = load()
    if lib is None:
        return None
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    if tri_c.ndim != 3 or tri_c.shape[1:] != (3, 3) or len(tri_c) > (0x7FFFFFFF // 2):
        return None
    tri_p = tri_c.ctypes.data_as(_C_DBL_P) if len(tri_c) else ctypes.cast(0, _C_DBL_P)
    handle = lib.dsff_body_sky_bvh_create(tri_p, len(tri_c))
    if not handle:
        return None
    return BodySkyBvh(lib, int(handle))


def body_sky_bvh_destroy(bvh: BodySkyBvh | None) -> None:
    """Release a `BodySkyBvh` handle (no-op if None or already closed)."""
    if bvh is not None:
        bvh.close()


def body_sky_bvh_query(
    bvh: BodySkyBvh,
    pts: np.ndarray,
    nrm: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
    *,
    threads: int = 1,
) -> np.ndarray | None:
    """Query sky visibility `(N,)` float64 using a persistent `BodySkyBvh` handle."""
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if hemi_c.ndim != 2 or hemi_c.shape[1] != 3 or len(hemi_c) == 0:
        raise ValueError("hemi must be a non-empty (n_rays, 3) array")
    if bvh is None or bvh.closed:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    if pts_c.ndim != 2 or pts_c.shape[1] != 3 or nrm_c.shape != pts_c.shape or len(hemi_c) > (0x7FFFFFFF // 3):
        return None
    sky = np.empty(len(pts_c), dtype=np.float64)
    if len(pts_c) == 0:
        return sky
    n_threads = max(1, int(threads))
    if n_threads > 1:
        rc = bvh._lib.dsff_body_sky_bvh_query_mt(
            _C_VOID_P(bvh._handle),
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            n_threads,
            sky.ctypes.data_as(_C_DBL_P),
        )
    else:
        rc = bvh._lib.dsff_body_sky_bvh_query(
            _C_VOID_P(bvh._handle),
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            sky.ctypes.data_as(_C_DBL_P),
        )
    return sky if rc == 0 else None


def ray_hits_bvh(
    bvh: BodySkyBvh,
    origins: np.ndarray,
    dirs: np.ndarray,
    *,
    t_min: float = 0.0,
    t_max: np.ndarray | float | None = None,
    two_sided: bool = True,
    compensated_dot: bool = False,
    inclusive_max: bool = False,
) -> np.ndarray | None:
    """Batch ray-any-hit test against a `BodySkyBvh` matching `_geom.ray_hit` semantics.

    Returns a `(n_rays,)` bool ndarray where True means any triangle hit in `(t_min, t_max)`
    (or `(t_min, t_max]` when `inclusive_max=True`). Set `compensated_dot=True` to match
    `cockpit.visibility._ray_hit` (`vec_dot_sum` / Python 3.12+ `sum()`).
    """
    if bvh is None or bvh.closed:
        return None
    orig_c = np.ascontiguousarray(origins, dtype=np.float64)
    dirs_c = np.ascontiguousarray(dirs, dtype=np.float64)
    if orig_c.ndim != 2 or orig_c.shape[1] != 3 or dirs_c.shape != orig_c.shape:
        return None
    n_rays = len(orig_c)
    hits = np.empty(n_rays, dtype=np.uint8)
    if n_rays == 0:
        return hits.view(bool)
    if t_max is None:
        tmax_p = ctypes.cast(0, _C_DBL_P)
        tmax_c = None
    elif np.ndim(t_max) == 0:
        tmax_c = np.full(n_rays, float(t_max), dtype=np.float64)
        tmax_p = tmax_c.ctypes.data_as(_C_DBL_P)
    else:
        tmax_c = np.ascontiguousarray(t_max, dtype=np.float64).ravel()
        if len(tmax_c) != n_rays:
            return None
        tmax_p = tmax_c.ctypes.data_as(_C_DBL_P)
    rc = bvh._lib.dsff_ray_hits_bvh(
        _C_VOID_P(bvh._handle),
        orig_c.ctypes.data_as(_C_DBL_P),
        dirs_c.ctypes.data_as(_C_DBL_P),
        n_rays,
        float(t_min),
        tmax_p,
        1 if two_sided else 0,
        1 if compensated_dot else 0,
        1 if inclusive_max else 0,
        hits.ctypes.data_as(_C_U8_P),
    )
    return hits.view(bool) if rc == 0 else None


class GridHandle:
    """Opaque persistent 3D spatial grid handle for repeated `grid_nearest` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int, n_pts: int) -> None:
        self._lib = lib
        self._handle = handle
        self.n_pts = n_pts

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native spatial grid handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_grid_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> GridHandle:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def nearest(
        self,
        queries: np.ndarray,
        k: int,
        slack: float,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
        """Query `k` nearest points on this persistent grid."""
        return grid_nearest_handle(self, queries, k, slack)


def grid_create(pts: np.ndarray, grid_meta: tuple, cell: float) -> GridHandle | None:
    """Create a persistent native spatial grid handle (owns dense table + copies of grid arrays)."""
    lib = load()
    if lib is None:
        return None
    lo, size, ckeys_s, codes_s, cstart_s, ccount_s, corder = grid_meta
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n_pts = len(pts_c)
    if n_pts <= 0:
        return None
    ck_c = np.ascontiguousarray(ckeys_s, dtype=np.int64).reshape(-1, 3)
    co_c = np.ascontiguousarray(codes_s, dtype=np.int64).ravel()
    cs_c = np.ascontiguousarray(cstart_s, dtype=np.int64).ravel()
    cc_c = np.ascontiguousarray(ccount_s, dtype=np.int64).ravel()
    ord_c = np.ascontiguousarray(corder, dtype=np.int64).ravel()
    if len(ord_c) != n_pts or not (len(ck_c) == len(co_c) == len(cs_c) == len(cc_c)):
        return None
    if int(ord_c.min()) < 0 or int(ord_c.max()) >= n_pts:
        return None
    if len(cs_c) and bool(np.any((cs_c < 0) | (cc_c < 0) | (cs_c > n_pts) | (cc_c > (n_pts - cs_c)))):
        return None
    handle = lib.dsff_grid_create(
        pts_c.ctypes.data_as(_C_DBL_P),
        n_pts,
        float(cell),
        int(lo[0]),
        int(lo[1]),
        int(lo[2]),
        int(size[0]),
        int(size[1]),
        int(size[2]),
        ck_c.ctypes.data_as(_C_I64_P),
        co_c.ctypes.data_as(_C_I64_P),
        cs_c.ctypes.data_as(_C_I64_P),
        cc_c.ctypes.data_as(_C_I64_P),
        len(co_c),
        ord_c.ctypes.data_as(_C_I64_P),
    )
    if not handle:
        return None
    return GridHandle(lib, int(handle), n_pts)


def grid_destroy(handle: GridHandle | None) -> None:
    """Release a `GridHandle` (no-op if None or already closed)."""
    if handle is not None:
        handle.close()


def grid_nearest_handle(
    handle: GridHandle,
    queries: np.ndarray,
    k: int,
    slack: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Query `k` nearest neighbours using a persistent `GridHandle`."""
    if handle is None or handle.closed:
        return None
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    n_pts = handle.n_pts
    if n_pts <= 0 or n_q <= 0 or k <= 0:
        return None
    want = min(int(k), n_pts)
    if want + 8 > 128 and n_pts > 128:
        return None
    out_d = np.empty((n_q, want), dtype=np.float64)
    out_i = np.empty((n_q, want), dtype=np.int64)
    out_c = np.empty(n_q, dtype=np.int64)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = handle._lib.dsff_grid_nearest_handle(
        _C_VOID_P(handle._handle),
        q_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        float(slack),
        out_d.ctypes.data_as(_C_DBL_P),
        out_i.ctypes.data_as(_C_I64_P),
        out_c.ctypes.data_as(_C_I64_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_d, out_i, out_c, out_slow


def _pack_alpha_cut_textures(alpha_textures) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pack per-material alpha-cutout masks (None if not alpha-tested) into flat C arrays."""
    n_mats = len(alpha_textures)
    offs = np.full(n_mats, -1, dtype=np.int64)
    ws = np.zeros(n_mats, dtype=np.int32)
    hs = np.zeros(n_mats, dtype=np.int32)
    chunks: list[np.ndarray] = []
    cursor = 0
    for idx, tex in enumerate(alpha_textures):
        if tex is None:
            continue
        arr = np.asarray(tex)
        if arr.ndim == 3 and arr.shape[2] >= 4:
            thresh = 128 if arr.dtype == np.uint8 else 0.5
            mask = np.ascontiguousarray(arr[:, :, 3] < thresh, dtype=np.uint8)
        elif arr.ndim == 2:
            mask = np.ascontiguousarray(arr != 0, dtype=np.uint8)
        else:
            continue
        h, w = mask.shape
        if h <= 0 or w <= 0:
            continue
        offs[idx] = cursor
        ws[idx] = w
        hs[idx] = h
        chunks.append(mask.ravel())
        cursor += h * w
    packed = np.concatenate(chunks) if chunks else np.zeros(1, dtype=np.uint8)
    return offs, ws, hs, packed


def car_render_opaque_alpha(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    width: int,
    height: int,
    back_bias: float,
    depth: np.ndarray,
    tri: np.ndarray,
    uv: np.ndarray,
    mat: np.ndarray,
    alpha_textures,
    *,
    bias_ctx=None,
    int_bias: tuple[float, float] = (0.0, 0.0),
    lens_bias: float = 0.0,
) -> bool:
    """Rasterize opaque triangles including optional alpha-cutout texture sampling (`_alpha_cut`).

    `alpha_textures` is a sequence indexed by material ID: `None` for opaque materials, or a
    `(H, W, 4)` float32 RGBA texture (drops where `alpha < 0.5`) or `(H, W)` bool/uint8 drop mask.
    """
    lib = load()
    if lib is None or width <= 0 or height <= 0:
        return False
    size = int(width) * int(height)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float32 or depth.size != size:
        return False
    if not tri.flags.c_contiguous or not tri.flags.writeable or tri.dtype != np.int64 or tri.size != size:
        return False
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    ids_c = np.ascontiguousarray(tri_ids, dtype=np.int64).ravel()
    back_c = np.ascontiguousarray(back, dtype=np.uint8).ravel()
    uv_c = np.ascontiguousarray(uv, dtype=np.float32).reshape(-1, 3, 2)
    mat_c = np.ascontiguousarray(mat, dtype=np.int32).ravel()
    offs, ws, hs, tex_cut = _pack_alpha_cut_textures(alpha_textures)
    if bias_ctx is not None:
        gw_c = np.ascontiguousarray(bias_ctx[0], dtype=np.float32).ravel()
        lw_c = np.ascontiguousarray(bias_ctx[1], dtype=np.float32).ravel()
        bl_c = np.ascontiguousarray(bias_ctx[2], dtype=np.uint8).ravel()
        gw_p, lw_p, bl_p = gw_c.ctypes.data_as(_C_FLT_P), lw_c.ctypes.data_as(_C_FLT_P), bl_c.ctypes.data_as(_C_U8_P)
    else:
        gw_p, lw_p, bl_p = ctypes.cast(0, _C_FLT_P), ctypes.cast(0, _C_FLT_P), ctypes.cast(0, _C_U8_P)
    lib.dsff_car_render_opaque_alpha(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        ids_c.ctypes.data_as(_C_I64_P),
        len(ids_c),
        back_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        float(back_bias),
        depth.ctypes.data_as(_C_FLT_P),
        tri.ctypes.data_as(_C_I64_P),
        gw_p,
        lw_p,
        bl_p,
        float(int_bias[0]),
        float(int_bias[1]),
        float(lens_bias),
        uv_c.ctypes.data_as(_C_FLT_P),
        mat_c.ctypes.data_as(_C_I32_P),
        offs.ctypes.data_as(_C_I64_P),
        ws.ctypes.data_as(_C_I32_P),
        hs.ctypes.data_as(_C_I32_P),
        len(offs),
        tex_cut.ctypes.data_as(_C_U8_P),
    )
    return True


def car_render_coverage(
    pos: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
) -> np.ndarray | None:
    """Fused projection + occupancy raster returning `(height, width)` bool mask (`car_render.coverage`)."""
    lib = load()
    if lib is None or width <= 0 or height <= 0:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3):
        return None
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    if eye_c.size != 3 or fwd_c.size != 3 or right_c.size != 3 or up_c.size != 3:
        return None
    mask = np.empty((int(height), int(width)), dtype=np.uint8)
    pos_p = pos_c.ctypes.data_as(_C_FLT_P) if len(pos_c) else ctypes.cast(0, _C_FLT_P)
    rc = lib.dsff_car_render_coverage(
        pos_p,
        len(pos_c),
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        mask.ctypes.data_as(_C_U8_P),
    )
    return mask.view(bool) if rc == 0 else None


def cov_iou_grid(
    cov: np.ndarray,
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    b_sum: int,
    tx1s: np.ndarray,
    ty1s: np.ndarray,
    heights: np.ndarray,
) -> np.ndarray | None:
    """Batch IoU scores for candidate `(tx1, ty1, height)` placements (`gui_assets._cov_iou_scorer`)."""
    lib = load()
    if lib is None:
        return None
    cov_c = np.ascontiguousarray(cov, dtype=np.uint8)
    valid_c = np.ascontiguousarray(obs_valid, dtype=np.uint8)
    car_c = np.ascontiguousarray(obs_car_valid, dtype=np.uint8)
    if cov_c.ndim != 2 or valid_c.ndim != 2 or car_c.shape != valid_c.shape:
        return None
    tx_c = np.ascontiguousarray(tx1s, dtype=np.int32).ravel()
    ty_c = np.ascontiguousarray(ty1s, dtype=np.int32).ravel()
    h_c = np.ascontiguousarray(heights, dtype=np.int32).ravel()
    n_cands = len(tx_c)
    if len(ty_c) != n_cands or len(h_c) != n_cands:
        return None
    scores = np.empty(n_cands, dtype=np.float64)
    if n_cands == 0:
        return scores
    rc = lib.dsff_cov_iou_grid(
        cov_c.ctypes.data_as(_C_U8_P),
        int(cov_c.shape[0]),
        int(cov_c.shape[1]),
        valid_c.ctypes.data_as(_C_U8_P),
        car_c.ctypes.data_as(_C_U8_P),
        int(valid_c.shape[0]),
        int(valid_c.shape[1]),
        int(b_sum),
        tx_c.ctypes.data_as(_C_I32_P),
        ty_c.ctypes.data_as(_C_I32_P),
        h_c.ctypes.data_as(_C_I32_P),
        n_cands,
        scores.ctypes.data_as(_C_DBL_P),
    )
    return scores if rc == 0 else None


def zbuffer_fragments(
    pos: np.ndarray,
    uvs: np.ndarray,
    x0: float,
    y0: float,
    width: int,
    height: int,
    *,
    cull_sign: int = 0,
    step_x: float = 0.005,
    step_y: float = 0.005,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Exact C++ translation of `dsf_materials._zbuffer_fragments`: returns `(sample_idx, z, u, v)`."""
    lib = load()
    if lib is None:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float64)
    uvs_c = np.ascontiguousarray(uvs, dtype=np.float64)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3) or uvs_c.ndim != 3 or uvs_c.shape != (len(pos_c), 3, 2):
        return None
    sp, zp, up, vp = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    pos_p = pos_c.ctypes.data_as(_C_DBL_P) if len(pos_c) else ctypes.cast(0, _C_DBL_P)
    uvs_p = uvs_c.ctypes.data_as(_C_DBL_P) if len(uvs_c) else ctypes.cast(0, _C_DBL_P)
    try:
        total = lib.dsff_zbuffer_fragments(
            pos_p,
            uvs_p,
            len(pos_c),
            float(x0),
            float(y0),
            int(width),
            int(height),
            int(cull_sign),
            float(step_x),
            float(step_y),
            ctypes.byref(sp),
            ctypes.byref(zp),
            ctypes.byref(up),
            ctypes.byref(vp),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_zbuffer_fragments allocation failed")
        s_arr = _take_array(sp.value or 0, total, np.int64)
        z_arr = _take_array(zp.value or 0, total, np.float64)
        u_arr = _take_array(up.value or 0, total, np.float64)
        v_arr = _take_array(vp.value or 0, total, np.float64)
    finally:
        for p in (sp, zp, up, vp):
            if p.value:
                lib.dsff_accel_free(p.value)
    return s_arr, z_arr, u_arr, v_arr


def dds_downsample_rgba(rgba: bytes | bytearray, width: int, height: int) -> tuple[bytearray, int, int] | None:
    """2x2 RGBA8 box filter matching `formats/dds.py:downsample` bit-for-bit (requires width, height >= 2)."""
    lib = load()
    if lib is None:
        return None
    w, h = int(width), int(height)
    if w < 2 or h < 2 or w > 0x7FFFFFFF or h > 0x7FFFFFFF or len(rgba) < w * h * 4:
        return None
    w2, h2 = w // 2, h // 2
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = bytearray(w2 * h2 * 4)
    dst = np.frombuffer(out, dtype=np.uint8)
    rc = lib.dsff_dds_downsample_rgba(src.ctypes.data_as(_C_U8_P), w, h, dst.ctypes.data_as(_C_U8_P))
    return (out, w2, h2) if rc == 0 else None


def ima_lookahead_blocks(x: np.ndarray, blocks: np.ndarray, lengths) -> bool:
    """In-place IMA ADPCM lookahead block refinement matching `wwise_bank._lookahead_blocks` bit-for-bit."""
    lib = load()
    if lib is None:
        return False
    x_c = np.ascontiguousarray(x, dtype=np.int32)
    if x_c.ndim != 2 or x_c.shape[1] != 64:
        return False
    n_blocks = len(x_c)
    if (
        not blocks.flags.c_contiguous
        or not blocks.flags.writeable
        or blocks.dtype != np.uint8
        or blocks.shape != (n_blocks, 36)
    ):
        return False
    len_c = np.ascontiguousarray(lengths, dtype=np.int64).ravel()
    x_p = x_c.ctypes.data_as(_C_I32_P) if n_blocks else ctypes.cast(0, _C_I32_P)
    b_p = blocks.ctypes.data_as(_C_U8_P) if n_blocks else ctypes.cast(0, _C_U8_P)
    l_p = len_c.ctypes.data_as(_C_I64_P) if len(len_c) else ctypes.cast(0, _C_I64_P)
    rc = lib.dsff_ima_lookahead_blocks(x_p, b_p, n_blocks, l_p, len(len_c))
    return rc == 0


def xds_untile(payload: bytes | bytearray | memoryview, blocks_w: int, blocks_h: int, block_size: int) -> bytes | None:
    """Xbox 360 tiled texture untiler + 16-bit byte swap matching `formats/xds.py:untile` bit-for-bit."""
    lib = load()
    if lib is None:
        return None
    bw, bh, bs = int(blocks_w), int(blocks_h), int(block_size)
    if bw <= 0 or bh <= 0 or bs < 2 or bs > 64 or (bs & (bs - 1)) != 0 or bw > 0x7FFFFFFF or bh > 0x7FFFFFFF:
        return None
    src = np.frombuffer(payload, dtype=np.uint8)
    out = np.empty(bw * bh * bs, dtype=np.uint8)
    src_p = src.ctypes.data_as(_C_U8_P) if len(src) else ctypes.cast(0, _C_U8_P)
    rc = lib.dsff_xds_untile(src_p, len(src), bw, bh, bs, out.ctypes.data_as(_C_U8_P))
    return out.tobytes() if rc == 0 else None


def plate_coverage(
    segs: np.ndarray,
    width: int,
    height: int,
    ss: int,
    stroke: float,
    outline: float,
    reach: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Exact nameplate stroke coverage rasterizer matching `gui_assets._plate_coverage`.

    Returns `(core_out, edge_out, unsure_coords)` where `unsure_coords` is an `(m, 4)` int32 array
    of `(px, py, sx, sy)` samples near the `stroke` / `stroke + outline` boundaries for exact
    Python `math.hypot` resolution; returns `None` if unavailable or inputs are out of range."""
    lib = load()
    if lib is None:
        return None
    if (
        isinstance(width, bool)
        or isinstance(height, bool)
        or isinstance(ss, bool)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or not isinstance(ss, int)
        or not (0 <= width <= 0x7FFFFFFF and 0 <= height <= 0x7FFFFFFF and 1 <= ss <= 0x7FFFFFFF)
    ):
        return None
    if width * height > 0x0FFFFFFF:
        return None
    arr = np.asarray(segs)
    if arr.ndim != 2 or arr.shape[1] != 4:
        return None
    n_segs = int(arr.shape[0])
    if n_segs > 0x0FFFFFFF:
        return None
    seg_c = np.ascontiguousarray(arr, dtype=np.float64)
    if width == 0 or height == 0:
        return (
            np.zeros((height, width), dtype=np.int64),
            np.zeros((height, width), dtype=np.int64),
            np.empty((0, 4), dtype=np.int32),
        )
    core_out = np.empty((height, width), dtype=np.int64)
    edge_out = np.empty((height, width), dtype=np.int64)
    unsure_cap = 4096
    unsure_buf = np.empty((unsure_cap, 4), dtype=np.int32)
    unsure_count = ctypes.c_int32(0)
    rc = lib.dsff_plate_coverage(
        seg_c.ctypes.data_as(_C_DBL_P) if n_segs else ctypes.cast(0, _C_DBL_P),
        n_segs,
        width,
        height,
        ss,
        float(stroke),
        float(outline),
        float(reach),
        core_out.ctypes.data_as(_C_I64_P),
        edge_out.ctypes.data_as(_C_I64_P),
        unsure_buf.ctypes.data_as(_C_I32_P),
        unsure_cap,
        ctypes.byref(unsure_count),
    )
    if rc != 0:
        return None
    return core_out, edge_out, unsure_buf[: unsure_count.value].copy()


def exposed_ray_visibility(
    tris: np.ndarray,
    occ_tris: np.ndarray,
    occ_zid: np.ndarray,
    dirs: np.ndarray,
    n_zones: int,
    *,
    ray_eps: float = 1e-3,
    ray_cell: float = 0.08,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Upper-hemisphere 7-probe ray-panel visibility matching `damage/exposed.py:_ray_panel_visibility`."""
    lib = load()
    if lib is None or n_zones < 0:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    o_c = np.ascontiguousarray(occ_tris, dtype=np.float64)
    z_c = np.ascontiguousarray(occ_zid, dtype=np.int8).ravel()
    d_c = np.ascontiguousarray(dirs, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3) or o_c.ndim != 3 or o_c.shape[1:] != (3, 3):
        return None
    if len(z_c) != len(o_c) or d_c.ndim != 2 or d_c.shape[1] != 3:
        return None
    n_tris = len(t_c)
    best_miss = np.empty(n_tris, dtype=np.float64)
    best_panel = np.empty((n_tris, int(n_zones)), dtype=np.float64)
    if n_tris == 0:
        return best_miss, best_panel
    o_p = o_c.ctypes.data_as(_C_DBL_P) if len(o_c) else ctypes.cast(0, _C_DBL_P)
    z_p = z_c.ctypes.data_as(_C_I8_P) if len(z_c) else ctypes.cast(0, _C_I8_P)
    d_p = d_c.ctypes.data_as(_C_DBL_P) if len(d_c) else ctypes.cast(0, _C_DBL_P)
    p_p = best_panel.ctypes.data_as(_C_DBL_P) if n_zones > 0 else ctypes.cast(0, _C_DBL_P)
    rc = lib.dsff_exposed_ray_visibility(
        t_c.ctypes.data_as(_C_DBL_P),
        n_tris,
        o_p,
        z_p,
        len(o_c),
        d_p,
        len(d_c),
        int(n_zones),
        float(ray_eps),
        float(ray_cell),
        best_miss.ctypes.data_as(_C_DBL_P),
        p_p,
    )
    return (best_miss, best_panel) if rc == 0 else None


def refine_box(
    cov: np.ndarray,
    box: tuple[int, int, int],
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    b_sum: int,
    step_xy: int,
    step_h: int,
    max_iters: int,
) -> tuple[int, int, int, float] | None:
    """Exact sequential coordinate descent matching `gui_assets._refine_box` bit-for-bit."""
    lib = load()
    if lib is None or max_iters < 0:
        return None
    cov_c = np.ascontiguousarray(cov, dtype=np.uint8)
    valid_c = np.ascontiguousarray(obs_valid, dtype=np.uint8)
    car_c = np.ascontiguousarray(obs_car_valid, dtype=np.uint8)
    if cov_c.ndim != 2 or valid_c.ndim != 2 or car_c.shape != valid_c.shape:
        return None
    tx1_in, ty1_in, ch_in = int(box[0]), int(box[1]), int(box[2])
    tx_out, ty_out, ch_out = _C_I32(), _C_I32(), _C_I32()
    best_out = _C_DBL()
    rc = lib.dsff_refine_box(
        cov_c.ctypes.data_as(_C_U8_P),
        int(cov_c.shape[0]),
        int(cov_c.shape[1]),
        valid_c.ctypes.data_as(_C_U8_P),
        car_c.ctypes.data_as(_C_U8_P),
        int(valid_c.shape[0]),
        int(valid_c.shape[1]),
        int(b_sum),
        tx1_in,
        ty1_in,
        ch_in,
        int(step_xy),
        int(step_h),
        int(max_iters),
        ctypes.byref(tx_out),
        ctypes.byref(ty_out),
        ctypes.byref(ch_out),
        ctypes.byref(best_out),
    )
    return (int(tx_out.value), int(ty_out.value), int(ch_out.value), float(best_out.value)) if rc == 0 else None


def _unpack_quad_tex(tex) -> tuple[np.ndarray | None, int, float, float, float, float] | None:
    if tex is None:
        return None, 0, 0.0, 0.0, 1.0, 1.0
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        has_xf = 1
    else:
        img = tex
        pu, pv, su, sv = 0.0, 0.0, 1.0, 1.0
        has_xf = 0
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    if img_c.ndim != 3 or img_c.shape[2] != 4:
        return None
    return img_c, has_xf, float(pu), float(pv), float(su), float(sv)


def dash_quad_layer_box(
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    mat,
    t,
    ox: float,
    oy: float,
    scale: float,
    colour,
    op: float,
    tex,
    *,
    pres_w: float = 1280.0,
    pres_h: float = 720.0,
) -> tuple | None:
    """Exact C++ translation of `dash_scene.Canvas._quad_layer_box`: returns `('empty',)` or `(y0, x0, rgb, a)`."""
    lib = load()
    if lib is None:
        return None
    col = np.array(colour, np.float32)
    op_a = np.float32(col[3] * op)
    if op_a == 0.0:
        return ("empty",)
    unpacked = _unpack_quad_tex(tex)
    if unpacked is None:
        return None
    img_c, has_xf, pu, pv, su, sv = unpacked
    img_p = img_c.ctypes.data_as(_C_FLT_P) if img_c is not None else ctypes.cast(0, _C_FLT_P)
    ih = int(img_c.shape[0]) if img_c is not None else 0
    iw = int(img_c.shape[1]) if img_c is not None else 0
    oy_c, ox_c, oh_c, ow_c, const_c = _C_I32(), _C_I32(), _C_I32(), _C_I32(), _C_I32()
    rgb_p, a_p = _C_VOID_P(), _C_VOID_P()
    try:
        rc = lib.dsff_dash_quad_layer_box(
            int(x0),
            int(x1),
            int(y0),
            int(y1),
            float(mat[0, 0]),
            float(mat[0, 1]),
            float(mat[1, 0]),
            float(mat[1, 1]),
            float(t[0]),
            float(t[1]),
            float(ox),
            float(oy),
            float(scale),
            float(pres_w),
            float(pres_h),
            float(col[0]),
            float(col[1]),
            float(col[2]),
            float(op_a),
            img_p,
            ih,
            iw,
            has_xf,
            pu,
            pv,
            su,
            sv,
            ctypes.byref(oy_c),
            ctypes.byref(ox_c),
            ctypes.byref(oh_c),
            ctypes.byref(ow_c),
            ctypes.byref(const_c),
            ctypes.byref(rgb_p),
            ctypes.byref(a_p),
        )
        if rc == 0:
            return ("empty",)
        if rc == -2:
            return None
        if rc < 0:
            raise MemoryError("dsff_dash_quad_layer_box allocation failed")
        h, w = int(oh_c.value), int(ow_c.value)
        if const_c.value:
            rgb = np.broadcast_to(col[:3] * op_a, (h, w, 3))
            alpha = np.broadcast_to(op_a, (h, w))
        else:
            rgb = np.empty((h, w, 3), dtype=np.float32)
            alpha = np.empty((h, w), dtype=np.float32)
            if h * w > 0:
                ctypes.memmove(rgb.ctypes.data, rgb_p.value or 0, rgb.nbytes)
                ctypes.memmove(alpha.ctypes.data, a_p.value or 0, alpha.nbytes)
    finally:
        if rgb_p.value:
            lib.dsff_accel_free(rgb_p.value)
        if a_p.value:
            lib.dsff_accel_free(a_p.value)
    return int(oy_c.value), int(ox_c.value), rgb, alpha


def dash_tjunction_hits(
    edges: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    orig_ids: np.ndarray,
    y_index: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Batch C++ translation of `digital_dash._edge_tjunction_hits`: returns `(offsets, hit_x, hit_y)`."""
    lib = load()
    if lib is None:
        return None
    e_c = np.ascontiguousarray(edges, dtype=np.float64).reshape(-1, 4)
    xs_c = np.ascontiguousarray(xs, dtype=np.float64).ravel()
    ys_c = np.ascontiguousarray(ys, dtype=np.float64).ravel()
    oid_c = np.ascontiguousarray(orig_ids, dtype=np.int32).ravel()
    n_edges = len(e_c)
    n_pts = len(xs_c)
    if len(ys_c) != n_pts or len(oid_c) != n_pts:
        return None
    if y_index is not None:
        ys_y_c = np.ascontiguousarray(y_index[0], dtype=np.float64).ravel()
        xs_y_c = np.ascontiguousarray(y_index[1], dtype=np.float64).ravel()
        oy_c = np.ascontiguousarray(y_index[2], dtype=np.int32).ravel()
        if len(ys_y_c) != n_pts or len(xs_y_c) != n_pts or len(oy_c) != n_pts:
            return None
        ys_y_p = ys_y_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
        xs_y_p = xs_y_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
        oy_p = oy_c.ctypes.data_as(_C_I32_P) if n_pts else ctypes.cast(0, _C_I32_P)
    else:
        ys_y_p = ctypes.cast(0, _C_DBL_P)
        xs_y_p = ctypes.cast(0, _C_DBL_P)
        oy_p = ctypes.cast(0, _C_I32_P)
    offsets = np.empty(n_edges + 1, dtype=np.int64)
    hx_p, hy_p = _C_VOID_P(), _C_VOID_P()
    e_p = e_c.ctypes.data_as(_C_DBL_P) if n_edges else ctypes.cast(0, _C_DBL_P)
    xs_p = xs_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
    ys_p = ys_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
    oid_p = oid_c.ctypes.data_as(_C_I32_P) if n_pts else ctypes.cast(0, _C_I32_P)
    try:
        total = lib.dsff_dash_tjunction_hits(
            e_p,
            n_edges,
            xs_p,
            ys_p,
            oid_p,
            ys_y_p,
            xs_y_p,
            oy_p,
            n_pts,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(hx_p),
            ctypes.byref(hy_p),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_dash_tjunction_hits allocation failed")
        hit_x = _take_array(hx_p.value or 0, total, np.float64)
        hit_y = _take_array(hy_p.value or 0, total, np.float64)
    finally:
        if hx_p.value:
            lib.dsff_accel_free(hx_p.value)
        if hy_p.value:
            lib.dsff_accel_free(hy_p.value)
    return offsets, hit_x, hit_y


def uv1_lookup_handle(
    handle: GridHandle,
    grid_values: np.ndarray,
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    k: int,
    slack: float,
    facing_weight: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Fused persistent-GridHandle nearest-k + UV1 closest-triangle scoring + Neumaier3 interpolation."""
    if handle is None or handle.closed:
        return None
    corners_p, edges_p, tnormals_p, tuvs_p = tri_data
    n_tris = len(corners_p)
    vals_c = (
        grid_values
        if (grid_values.dtype == np.int64 and grid_values.flags.c_contiguous and grid_values.ndim == 1)
        else np.ascontiguousarray(grid_values, dtype=np.int64).ravel()
    )
    q_c = (
        q_pts
        if (q_pts.dtype == np.float64 and q_pts.flags.c_contiguous and q_pts.ndim == 2 and q_pts.shape[1] == 3)
        else np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    )
    has_c = (
        has_nrm.view(np.uint8).ravel()
        if (isinstance(has_nrm, np.ndarray) and has_nrm.dtype in (np.uint8, np.bool_) and has_nrm.flags.c_contiguous)
        else np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    )
    nrm_c = (
        nrm_pts
        if (nrm_pts.dtype == np.float64 and nrm_pts.flags.c_contiguous and nrm_pts.ndim == 2 and nrm_pts.shape[1] == 3)
        else np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    )
    n_q = len(q_c)
    if len(vals_c) != handle.n_pts or len(has_c) != n_q or len(nrm_c) != n_q or n_tris <= 0 or k <= 0:
        return None
    out_u = np.empty(n_q, dtype=np.float64)
    out_v = np.empty(n_q, dtype=np.float64)
    out_tri = np.empty(n_q, dtype=np.int64)
    out_bad = np.empty(n_q, dtype=np.uint8)
    if n_q == 0:
        return out_u, out_v, out_tri, out_bad.view(bool)
    rc = handle._lib.dsff_uv1_lookup_handle(
        _C_VOID_P(handle._handle),
        vals_c.ctypes.data_as(_C_I64_P),
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        tuvs_p.ctypes.data_as(_C_DBL_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        float(slack),
        float(facing_weight),
        out_u.ctypes.data_as(_C_DBL_P),
        out_v.ctypes.data_as(_C_DBL_P),
        out_tri.ctypes.data_as(_C_I64_P),
        out_bad.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_u, out_v, out_tri, out_bad.view(bool)


class DamageVotesHandle:
    """Opaque persistent CSR block-index handle for repeated `damage_votes` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int) -> None:
        self._lib = lib
        self._handle = handle

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native votes handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_damage_votes_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> DamageVotesHandle:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def query(
        self,
        q_pts: np.ndarray,
        has_nrm: np.ndarray,
        nrm_pts: np.ndarray,
        cell: float,
        facing_weight: float,
        reach: float | None,
    ) -> tuple[np.ndarray, np.ndarray] | None:
        return damage_votes_query(self, q_pts, has_nrm, nrm_pts, cell, facing_weight, reach)


def damage_votes_create(tri_data: tuple) -> DamageVotesHandle | None:
    """Build a persistent native CSR block index over damage vote triangles."""
    lib = load()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, lo_p, hi_p, rank_p, pair_p = tri_data
    corners_c = np.ascontiguousarray(corners_p, dtype=np.float64)
    edges_c = np.ascontiguousarray(edges_p, dtype=np.float64)
    tnormals_c = np.ascontiguousarray(tnormals_p, dtype=np.float64)
    lo_c = np.ascontiguousarray(lo_p, dtype=np.int64)
    hi_c = np.ascontiguousarray(hi_p, dtype=np.int64)
    rank_c = np.ascontiguousarray(rank_p, dtype=np.int32)
    pair_c = np.ascontiguousarray(pair_p, dtype=np.int32)
    n_tris = int(corners_c.shape[0]) if corners_c.ndim >= 1 else -1
    if n_tris < 0 or n_tris > 0x7FFFFFFF:
        return None
    if (
        corners_c.shape not in ((n_tris, 9), (n_tris, 3, 3))
        or edges_c.shape not in ((n_tris, 6), (n_tris, 2, 3))
        or tnormals_c.shape != (n_tris, 3)
        or lo_c.shape != (n_tris, 3)
        or hi_c.shape != (n_tris, 3)
        or rank_c.shape != (n_tris,)
        or pair_c.shape != (n_tris,)
    ):
        return None
    c_p = corners_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    e_p = edges_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    n_p = tnormals_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    l_p = lo_c.ctypes.data_as(_C_I64_P) if n_tris else ctypes.cast(0, _C_I64_P)
    h_p = hi_c.ctypes.data_as(_C_I64_P) if n_tris else ctypes.cast(0, _C_I64_P)
    r_p = rank_c.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P)
    p_p = pair_c.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P)
    handle = lib.dsff_damage_votes_create(c_p, e_p, n_p, l_p, h_p, r_p, p_p, n_tris)
    return DamageVotesHandle(lib, int(handle)) if handle else None


def damage_votes_destroy(handle: DamageVotesHandle | None) -> None:
    """Release a `DamageVotesHandle` (no-op if None or already closed)."""
    if handle is not None:
        handle.close()


def damage_votes_query(
    handle: DamageVotesHandle,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    cell: float,
    facing_weight: float,
    reach: float | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Query panel votes using a persistent `DamageVotesHandle`."""
    if handle is None or handle.closed:
        return None
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    if len(has_c) != n_q or len(nrm_c) != n_q:
        return None
    out_pair = np.empty(n_q, dtype=np.int32)
    out_slow = np.empty(n_q, dtype=np.uint8)
    if n_q == 0:
        return out_pair, out_slow.view(bool)
    rc = handle._lib.dsff_damage_votes_query(
        _C_VOID_P(handle._handle),
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        float(cell),
        float(facing_weight),
        1 if reach is not None else 0,
        float(reach) if reach is not None else 0.0,
        out_pair.ctypes.data_as(_C_I32_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    return (out_pair, out_slow.view(bool)) if rc == 0 else None


def exposed_smooth_labels(
    labels: np.ndarray,
    areas: np.ndarray,
    corners: np.ndarray,
    *,
    passes: int = 2,
    island_area: float = 0.08,
    island_triangles: int = 3,
    island_area_max: float = 0.3,
) -> tuple[np.ndarray, int] | None:
    """Exact C++ translation of `damage/exposed.py:smooth_labels` on int32 label IDs & int64 `(N, 3, 3)` corners."""
    lib = load()
    if lib is None or passes < 0:
        return None
    lbl_c = np.array(labels, dtype=np.int32, copy=True, order="C").ravel()
    areas_c = np.ascontiguousarray(areas, dtype=np.float64).ravel()
    corners_c = np.ascontiguousarray(corners, dtype=np.int64)
    n = len(lbl_c)
    if len(areas_c) != n or (n > 0 and corners_c.shape != (n, 3, 3)):
        return None
    if n == 0:
        return lbl_c, 0
    merged = _C_I32()
    rc = lib.dsff_exposed_smooth_labels(
        lbl_c.ctypes.data_as(_C_I32_P),
        areas_c.ctypes.data_as(_C_DBL_P),
        corners_c.ctypes.data_as(_C_I64_P),
        n,
        int(passes),
        float(island_area),
        int(island_triangles),
        float(island_area_max),
        ctypes.byref(merged),
    )
    return (lbl_c, int(merged.value)) if rc == 0 else None


def encode_vertices(
    stride: int,
    pos: np.ndarray,
    uv0: np.ndarray,
    uv1: np.ndarray | None,
    normal: np.ndarray,
    s9,
    sky: np.ndarray,
    *,
    position_scale: float = 4096.0,
) -> bytes | None:
    """Exact batch DSF vertex encoder matching `forza2dsf/vertices.py:encode_vertices_batch` (strides 32/28/20)."""
    lib = load()
    if lib is None or stride not in (32, 28, 20):
        return None
    pos_c = (
        pos
        if (
            isinstance(pos, np.ndarray)
            and pos.dtype == np.float64
            and pos.flags.c_contiguous
            and pos.ndim == 2
            and pos.shape[1] == 3
        )
        else np.ascontiguousarray(pos, dtype=np.float64).reshape(-1, 3)
    )
    n = len(pos_c)
    if n == 0:
        return b""
    uv0_c = (
        uv0
        if (
            isinstance(uv0, np.ndarray)
            and uv0.dtype == np.float64
            and uv0.flags.c_contiguous
            and uv0.ndim == 2
            and uv0.shape[1] == 2
        )
        else np.ascontiguousarray(uv0, dtype=np.float64).reshape(-1, 2)
    )
    nrm_c = (
        normal
        if (
            isinstance(normal, np.ndarray)
            and normal.dtype == np.float64
            and normal.flags.c_contiguous
            and normal.ndim == 2
            and normal.shape[1] == 3
        )
        else np.ascontiguousarray(normal, dtype=np.float64).reshape(-1, 3)
    )
    sky_c = (
        sky
        if (isinstance(sky, np.ndarray) and sky.dtype == np.float64 and sky.flags.c_contiguous and sky.ndim == 1)
        else np.ascontiguousarray(sky, dtype=np.float64).ravel()
    )
    if len(uv0_c) != n or len(nrm_c) != n or len(sky_c) != n:
        return None
    if stride == 32:
        if uv1 is None:
            return None
        uv1_c = (
            uv1
            if (
                isinstance(uv1, np.ndarray)
                and uv1.dtype == np.float64
                and uv1.flags.c_contiguous
                and uv1.ndim == 2
                and uv1.shape[1] == 2
            )
            else np.ascontiguousarray(uv1, dtype=np.float64).reshape(-1, 2)
        )
        if len(uv1_c) != n:
            return None
        uv1_p = uv1_c.ctypes.data_as(_C_DBL_P)
    else:
        uv1_p = ctypes.cast(0, _C_DBL_P)
    if isinstance(s9, np.ndarray):
        s9_c = np.ascontiguousarray(s9.view(np.uint8)).ravel()
    elif isinstance(s9, (bytes, bytearray, memoryview)):
        s9_c = np.frombuffer(s9, dtype=np.uint8)
    else:
        s9_c = np.frombuffer(b"".join(s9), dtype=np.uint8)
    if len(s9_c) != n * 4:
        return None
    out = np.empty(n * stride, dtype=np.uint8)
    rc = lib.dsff_encode_vertices(
        int(stride),
        pos_c.ctypes.data_as(_C_DBL_P),
        uv0_c.ctypes.data_as(_C_DBL_P),
        uv1_p,
        nrm_c.ctypes.data_as(_C_DBL_P),
        s9_c.ctypes.data_as(_C_U8_P),
        sky_c.ctypes.data_as(_C_DBL_P),
        n,
        float(position_scale),
        out.ctypes.data_as(_C_U8_P),
    )
    return out.tobytes() if rc == 0 else None


def emblem_cluster_3d(tri_p: np.ndarray, gap: float) -> np.ndarray | None:
    """Exact C++ spatial-grid union-find clustering matching `gui_assets._cluster_triangles_3d`."""
    lib = load()
    if lib is None:
        return None
    tp = np.ascontiguousarray(tri_p, dtype=np.float64)
    if tp.ndim != 3 or tp.shape[1:] != (3, 3):
        return None
    n = int(tp.shape[0])
    out = np.empty(n, dtype=np.int32)
    if n == 0:
        return out
    rc = lib.dsff_emblem_cluster_3d(
        tp.ctypes.data_as(_C_DBL_P),
        n,
        float(gap),
        out.ctypes.data_as(_C_I32_P),
    )
    return out if rc == 0 else None


def emblem_rasterize(
    px_x: np.ndarray,
    px_y: np.ndarray,
    z2: np.ndarray,
    f_uv: np.ndarray,
    f_cn: np.ndarray,
    is_chrome: np.ndarray,
    normal: np.ndarray,
    tex_rgba: np.ndarray,
    img_w: int,
    img_h: int,
    alpha_cut: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ orthographic badge rasterizer matching `gui_assets._rasterize_emblem_cluster`."""
    lib = load()
    if lib is None or img_w <= 0 or img_h <= 0:
        return None
    x_c = np.ascontiguousarray(px_x, dtype=np.float64)
    y_c = np.ascontiguousarray(px_y, dtype=np.float64)
    z_c = np.ascontiguousarray(z2, dtype=np.float64)
    uv_c = np.ascontiguousarray(f_uv, dtype=np.float64)
    cn_c = np.ascontiguousarray(f_cn, dtype=np.float64)
    ch_c = np.ascontiguousarray(is_chrome, dtype=np.uint8)
    nrm_c = np.ascontiguousarray(normal, dtype=np.float64).ravel()
    tex_c = np.ascontiguousarray(tex_rgba, dtype=np.uint8)
    n_tris = int(x_c.shape[0])
    if (
        x_c.shape != (n_tris, 3)
        or y_c.shape != (n_tris, 3)
        or z_c.shape != (n_tris, 3)
        or uv_c.shape != (n_tris, 3, 2)
        or cn_c.shape != (n_tris, 3)
        or ch_c.shape != (n_tris,)
        or nrm_c.shape != (3,)
        or tex_c.ndim != 3
        or tex_c.shape[2] != 4
    ):
        return None
    out_rgba = np.empty((img_h, img_w, 4), dtype=np.uint8)
    out_ndot = np.empty((img_h, img_w), dtype=np.float32)
    rc = lib.dsff_emblem_rasterize(
        x_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        y_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        z_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        uv_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        cn_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        ch_c.ctypes.data_as(_C_U8_P) if n_tris else ctypes.cast(0, _C_U8_P),
        n_tris,
        nrm_c.ctypes.data_as(_C_DBL_P),
        tex_c.ctypes.data_as(_C_U8_P),
        int(tex_c.shape[0]),
        int(tex_c.shape[1]),
        int(img_w),
        int(img_h),
        int(alpha_cut),
        out_rgba.ctypes.data_as(_C_U8_P),
        out_ndot.ctypes.data_as(_C_FLT_P),
    )
    return (out_rgba, out_ndot) if rc == 0 else None


def car_render_shade_studio(
    nn: np.ndarray,
    uv: np.ndarray,
    occ_1d: np.ndarray,
    rr: np.ndarray,
    ao_1d: np.ndarray | None,
    light: np.ndarray,
    sh,
    lighting,
    mat_mode: int,
    base_col: np.ndarray,
    paint,
    tex_u8: np.ndarray | None,
    u8_srgb_lin: np.ndarray,
    u8_f32: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ studio shader matching `car_render._shade_studio`."""
    lib = load()
    if lib is None:
        return None
    nn_c = np.ascontiguousarray(nn, dtype=np.float64)
    rr_c = np.ascontiguousarray(rr, dtype=np.float64)
    occ_c = np.ascontiguousarray(occ_1d, dtype=np.float32).ravel()
    light_c = np.ascontiguousarray(light, dtype=np.float64).ravel()
    base_c = np.ascontiguousarray(base_col, dtype=np.float32).ravel()
    n = int(nn_c.shape[0])
    if nn_c.shape != (n, 3) or rr_c.shape != (n, 3) or len(occ_c) != n or len(light_c) != 3 or len(base_c) != 3:
        return None
    out_rgb = np.empty((n, 3), dtype=np.float32)
    out_f = np.empty(n, dtype=np.float32)
    if n == 0:
        return out_rgb, out_f
    if ao_1d is not None and lighting.ao_direct:
        ao_c = np.ascontiguousarray(ao_1d, dtype=np.float64).ravel()
        if len(ao_c) != n:
            return None
        ao_p = ao_c.ctypes.data_as(_C_DBL_P)
    else:
        ao_p = ctypes.cast(0, _C_DBL_P)
    if tex_u8 is not None:
        if tex_u8.dtype != np.uint8 or tex_u8.ndim != 3 or tex_u8.shape[2] != 4:
            return None
        uv_c = np.ascontiguousarray(uv, dtype=np.float64)
        if uv_c.shape != (n, 2):
            return None
        tex_c = np.ascontiguousarray(tex_u8, dtype=np.uint8)
        srgb_c = np.ascontiguousarray(u8_srgb_lin, dtype=np.float32)
        f32_c = np.ascontiguousarray(u8_f32, dtype=np.float32)
        uv_p = uv_c.ctypes.data_as(_C_DBL_P)
        tex_p = tex_c.ctypes.data_as(_C_U8_P)
        th, tw = int(tex_c.shape[0]), int(tex_c.shape[1])
        srgb_p = srgb_c.ctypes.data_as(_C_FLT_P)
        f32_p = f32_c.ctypes.data_as(_C_FLT_P)
    else:
        uv_p = ctypes.cast(0, _C_DBL_P)
        tex_p = ctypes.cast(0, _C_U8_P)
        th, tw = 0, 0
        srgb_p = ctypes.cast(0, _C_FLT_P)
        f32_p = ctypes.cast(0, _C_FLT_P)
    if paint is not None:
        c2_c = np.asarray(paint.c2, dtype=np.float32)
        c3_c = np.asarray(paint.c3, dtype=np.float32)
        has_paint = 1
        c2_p = c2_c.ctypes.data_as(_C_FLT_P)
        c3_p = c3_c.ctypes.data_as(_C_FLT_P)
        p_pow = float(paint.power)
        p_bias = float(paint.bias)
    else:
        has_paint = 0
        c2_p = ctypes.cast(0, _C_FLT_P)
        c3_p = ctypes.cast(0, _C_FLT_P)
        p_pow = 1.0
        p_bias = 0.0
    spec_scale = float(lighting.key if lighting.spec is None else lighting.spec)
    rc = lib.dsff_car_render_shade_studio(
        nn_c.ctypes.data_as(_C_DBL_P),
        uv_p,
        occ_c.ctypes.data_as(_C_FLT_P),
        rr_c.ctypes.data_as(_C_DBL_P),
        ao_p,
        n,
        light_c.ctypes.data_as(_C_DBL_P),
        float(sh.diffuse),
        float(sh.f0),
        float(sh.reflect),
        float(sh.gloss),
        float(sh.highlight),
        float(sh.power),
        float(lighting.env),
        float(lighting.ambient),
        float(lighting.key),
        spec_scale,
        float(lighting.ground),
        1 if (lighting.ao_direct and ao_1d is not None) else 0,
        int(mat_mode),
        base_c.ctypes.data_as(_C_FLT_P),
        has_paint,
        c2_p,
        c3_p,
        p_pow,
        p_bias,
        tex_p,
        th,
        tw,
        srgb_p,
        f32_p,
        out_rgb.ctypes.data_as(_C_FLT_P),
        out_f.ctypes.data_as(_C_FLT_P),
    )
    return (out_rgb, out_f) if rc == 0 else None


def paint_solve(t_lin: np.ndarray, light: float, la: float, iters: int, black, lut: np.ndarray) -> np.ndarray | None:
    """Exact C++ paint albedo solver matching `convert/paint.py:_solve`."""
    lib = load()
    if lib is None:
        return None
    tl_c = np.ascontiguousarray(t_lin, dtype=np.float64).ravel()
    if tl_c.shape != (3,):
        return None
    blk_arr = np.broadcast_to(np.asarray(black, dtype=np.float64), (3,))
    blk_c = np.ascontiguousarray(blk_arr, dtype=np.float64)
    lut_c = np.ascontiguousarray(lut, dtype=np.float64)
    if lut_c.ndim != 4 or lut_c.shape[0] != lut_c.shape[1] or lut_c.shape[0] != lut_c.shape[2] or lut_c.shape[3] != 3:
        return None
    out = np.empty(3, dtype=np.float64)
    rc = lib.dsff_paint_solve(
        tl_c.ctypes.data_as(_C_DBL_P),
        float(light),
        float(la),
        int(iters),
        blk_c.ctypes.data_as(_C_DBL_P),
        lut_c.ctypes.data_as(_C_DBL_P),
        int(lut_c.shape[0]),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def dash_edram_to_srgb_u8(src: np.ndarray, lut: np.ndarray, dst: np.ndarray | None = None) -> np.ndarray | None:
    """Exact C++ replacement for `dash_scene.edram_to_srgb_u8` (supports strided 3D RGB slices)."""
    lib = load()
    if lib is None:
        return None
    lut_c = (
        lut
        if (lut.dtype == np.uint8 and lut.flags.c_contiguous and lut.ndim == 1)
        else np.ascontiguousarray(lut, dtype=np.uint8).ravel()
    )
    if (
        src.dtype == np.float32
        and src.ndim == 3
        and src.strides[2] == 4
        and src.strides[1] == src.shape[2] * 4
        and src.strides[0] >= src.shape[1] * src.shape[2] * 4
        and src.strides[0] % 4 == 0
    ):
        h = int(src.shape[0])
        row_elems = int(src.shape[1] * src.shape[2])
        src_row_stride = int(src.strides[0] // 4)
        if (
            dst is not None
            and dst.dtype == np.uint8
            and dst.shape == src.shape
            and dst.flags.writeable
            and dst.strides[2] == 1
            and dst.strides[1] == dst.shape[2]
            and dst.strides[0] >= row_elems
        ):
            out = dst
            dst_row_stride = int(dst.strides[0])
        else:
            out = np.empty(src.shape, dtype=np.uint8)
            dst_row_stride = row_elems
        rc = lib.dsff_dash_edram_to_srgb_u8(
            src.ctypes.data_as(_C_FLT_P),
            src_row_stride,
            h,
            row_elems,
            lut_c.ctypes.data_as(_C_U8_P),
            int(lut_c.size),
            out.ctypes.data_as(_C_U8_P),
            dst_row_stride,
        )
        if rc != 0:
            return None
        if dst is not None and out is not dst:
            dst[:] = out
            return dst
        return out
    src_c = src if (src.dtype == np.float32 and src.flags.c_contiguous) else np.ascontiguousarray(src, dtype=np.float32)
    out = (
        dst
        if (dst is not None and dst.dtype == np.uint8 and dst.shape == src_c.shape and dst.flags["C_CONTIGUOUS"])
        else np.empty(src_c.shape, dtype=np.uint8)
    )
    rc = lib.dsff_dash_edram_to_srgb_u8(
        src_c.ctypes.data_as(_C_FLT_P),
        int(src_c.size),
        1,
        int(src_c.size),
        lut_c.ctypes.data_as(_C_U8_P),
        int(lut_c.size),
        out.ctypes.data_as(_C_U8_P),
        int(src_c.size),
    )
    if rc != 0:
        return None
    if dst is not None and out is not dst:
        dst[:] = out
        return dst
    return out


def dash_downsample_2x2(buf: np.ndarray, rows: int, w: int) -> np.ndarray | None:
    """Exact C++ 2x2 float32 box downsample matching `dash_scene._downsample_canvas` (ss=2)."""
    lib = load()
    if lib is None or buf.dtype != np.float32 or rows < 0 or w < 0:
        return None
    if buf.ndim == 3:
        ch = int(buf.shape[2])
        if buf.strides[2] != 4 or buf.strides[1] != ch * 4 or buf.strides[0] % (ch * 4) != 0:
            return None
        stride_px = int(buf.strides[0] // (ch * 4))
        out = np.empty((rows, w, ch), dtype=np.float32)
    elif buf.ndim == 2:
        ch = 1
        if buf.strides[1] != 4 or buf.strides[0] % 4 != 0:
            return None
        stride_px = int(buf.strides[0] // 4)
        out = np.empty((rows, w), dtype=np.float32)
    else:
        return None
    if rows == 0 or w == 0:
        return out
    rc = lib.dsff_dash_downsample_2x2(
        buf.ctypes.data_as(_C_FLT_P),
        stride_px,
        int(rows),
        int(w),
        ch,
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def gr2_deltas(
    parents: np.ndarray,
    is_const: np.ndarray,
    const_mats: np.ndarray,
    knot_offs: np.ndarray,
    ctrl_offs: np.ndarray,
    knots: np.ndarray,
    controls: np.ndarray,
    basis: np.ndarray,
    basis_inv: np.ndarray,
    mesh_bone_idx: np.ndarray,
    inverse_world: np.ndarray,
    time: float,
) -> np.ndarray | None:
    """Exact C++ GR2 skeleton evaluation matching `formats/forza_gr2.py:Model.deltas`."""
    lib = load()
    if lib is None:
        return None
    n_bones = int(parents.shape[0])
    n_mesh = int(mesh_bone_idx.shape[0])
    out = np.empty((n_mesh, 4, 4), dtype=np.float64)
    if n_mesh == 0:
        return out
    rc = lib.dsff_gr2_deltas(
        n_bones,
        parents.ctypes.data_as(_C_I32_P),
        is_const.ctypes.data_as(_C_U8_P),
        const_mats.ctypes.data_as(_C_DBL_P),
        knot_offs.ctypes.data_as(_C_I32_P),
        ctrl_offs.ctypes.data_as(_C_I32_P),
        knots.ctypes.data_as(_C_DBL_P) if knots.size else ctypes.cast(0, _C_DBL_P),
        controls.ctypes.data_as(_C_DBL_P) if controls.size else ctypes.cast(0, _C_DBL_P),
        basis.ctypes.data_as(_C_DBL_P),
        basis_inv.ctypes.data_as(_C_DBL_P),
        n_mesh,
        mesh_bone_idx.ctypes.data_as(_C_I32_P),
        inverse_world.ctypes.data_as(_C_DBL_P),
        float(time),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


# --- TRACK 1 ---

_SIGNATURES.update(
    {
        "dsff_dedup_pos_nrm": ([_C_DBL_P, _C_DBL_P, _C_I64, _C_I64_P, _C_I64_P], _C_I64),
        "dsff_body_sky_bvh_query_union": (
            [_C_VOID_P, _C_VOID_P, _C_DBL_P, _C_DBL_P, _C_I64, _C_DBL_P, _C_I32, _C_DBL, _C_DBL_P],
            _C_I32,
        ),
        "dsff_ray_hits_bvh_transformed": (
            [
                _C_VOID_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_I64,
                _C_DBL,
                _C_DBL_P,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_U8_P,
            ],
            _C_I32,
        ),
        "dsff_visible_triangles_eyes": (
            [
                _C_DBL_P,
                _C_U8_P,
                _C_I64,
                _C_DBL_P,
                _C_I32,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_U8_P,
            ],
            _C_I32,
        ),
        "dsff_wheel_turn_bvh_create": ([_C_DBL_P, _C_DBL_P, _C_I64], _C_VOID_P),
        "dsff_wheel_turn_bvh_destroy": ([_C_VOID_P], None),
        "dsff_wheel_turn_bvh_query": ([_C_VOID_P, _C_DBL_P, _C_I64, _C_DBL_P], _C_I32),
    }
)


def dedup_pos_nrm(pts: np.ndarray, nrm: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Fast O(N) hash-table deduplication of `(pts, nrm)` float64 rows, canonicalising -0.0 to +0.0."""
    lib = load()
    if lib is None:
        return None
    p = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n = np.ascontiguousarray(nrm, dtype=np.float64).reshape(-1, 3)
    if len(p) != len(n):
        return None
    n_pts = int(len(p))
    if n_pts == 0:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 3), dtype=np.float64),
            np.empty(0, dtype=np.intp),
        )
    first = np.empty(n_pts, dtype=np.int64)
    inv = np.empty(n_pts, dtype=np.int64)
    n_uniq = int(
        lib.dsff_dedup_pos_nrm(
            p.ctypes.data_as(_C_DBL_P),
            n.ctypes.data_as(_C_DBL_P),
            n_pts,
            first.ctypes.data_as(_C_I64_P),
            inv.ctypes.data_as(_C_I64_P),
        )
    )
    if n_uniq < 0:
        return None
    idx = first[:n_uniq].astype(np.intp, copy=False)
    return (
        np.ascontiguousarray(p[idx], dtype=np.float64),
        np.ascontiguousarray(n[idx], dtype=np.float64),
        inv.astype(np.intp, copy=False),
    )


def body_sky_bvh_query_union(
    base_bvh: BodySkyBvh,
    extra_bvh: BodySkyBvh,
    pts: np.ndarray,
    nrm: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
) -> np.ndarray | None:
    """Query `body_sky` against `base_bvh U extra_bvh` without rebuilding `base_bvh`."""
    lib = load()
    if lib is None or base_bvh is None or extra_bvh is None or base_bvh.closed or extra_bvh.closed:
        return None
    p = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n = np.ascontiguousarray(nrm, dtype=np.float64).reshape(-1, 3)
    h = np.ascontiguousarray(hemi, dtype=np.float64).reshape(-1, 3)
    if len(p) != len(n) or len(h) == 0:
        return None
    out = np.empty(len(p), dtype=np.float64)
    if len(p) == 0:
        return out
    rc = lib.dsff_body_sky_bvh_query_union(
        base_bvh._handle,
        extra_bvh._handle,
        p.ctypes.data_as(_C_DBL_P),
        n.ctypes.data_as(_C_DBL_P),
        int(len(p)),
        h.ctypes.data_as(_C_DBL_P),
        int(len(h)),
        float(normal_eps),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def ray_hits_bvh_transformed(
    bvh: BodySkyBvh,
    origins: np.ndarray,
    dirs: np.ndarray,
    hub: tuple[float, float, float],
    side: float,
    *,
    t_min: float = 1e-9,
    t_max: float | np.ndarray | None = None,
    two_sided: bool = True,
    compensated_dot: bool = False,
    inclusive_max: bool = True,
) -> np.ndarray | None:
    """Any-hit query against body-space `bvh` transformed into hub frame `(tri - hub) * (side, 1, side)`."""
    lib = load()
    if lib is None or bvh is None or bvh.closed:
        return None
    orig_c = np.ascontiguousarray(origins, dtype=np.float64).reshape(-1, 3)
    dir_c = np.ascontiguousarray(dirs, dtype=np.float64).reshape(-1, 3)
    if len(orig_c) != len(dir_c):
        return None
    n_rays = int(len(orig_c))
    out = np.empty(n_rays, dtype=np.uint8)
    if n_rays == 0:
        return out.astype(bool)
    if t_max is None:
        tmax_ptr = ctypes.cast(0, _C_DBL_P)
        tmax_c = None
    elif np.ndim(t_max) == 0:
        tmax_c = np.full(n_rays, float(t_max), dtype=np.float64)
        tmax_ptr = tmax_c.ctypes.data_as(_C_DBL_P)
    else:
        tmax_c = np.ascontiguousarray(t_max, dtype=np.float64).reshape(-1)
        if len(tmax_c) != n_rays:
            return None
        tmax_ptr = tmax_c.ctypes.data_as(_C_DBL_P)
    rc = lib.dsff_ray_hits_bvh_transformed(
        bvh._handle,
        orig_c.ctypes.data_as(_C_DBL_P),
        dir_c.ctypes.data_as(_C_DBL_P),
        n_rays,
        float(t_min),
        tmax_ptr,
        1 if two_sided else 0,
        1 if compensated_dot else 0,
        1 if inclusive_max else 0,
        float(hub[0]),
        float(hub[1]),
        float(hub[2]),
        float(side),
        out.ctypes.data_as(_C_U8_P),
    )
    return out.astype(bool) if rc == 0 else None


def visible_triangles_eyes(
    points: np.ndarray,
    glass: np.ndarray,
    eyes,
    resolution: int,
    near_plane: float,
    near_sq: float,
    tiny_slack: float,
    seen: np.ndarray,
) -> bool:
    """Fused multi-eye cockpit visibility pass over `(T, 3, 3)` points and `(E, 3)` eyes."""
    lib = load()
    if lib is None:
        return False
    pts_c = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 3, 3)
    glass_u8 = np.ascontiguousarray(glass, dtype=np.uint8).reshape(-1)
    eyes_c = np.ascontiguousarray(eyes, dtype=np.float64).reshape(-1, 3)
    n_tris = int(len(pts_c))
    n_eyes = int(len(eyes_c))
    if len(glass_u8) != n_tris or len(seen) != n_tris:
        return False
    if n_tris == 0 or n_eyes == 0:
        return True
    seen_u8 = seen.view(np.uint8) if (seen.dtype == np.bool_ and seen.flags.c_contiguous) else None
    if seen_u8 is None:
        seen_buf = np.ascontiguousarray(seen, dtype=np.uint8)
        target = seen_buf
    else:
        seen_buf = None
        target = seen_u8
    rc = lib.dsff_visible_triangles_eyes(
        pts_c.ctypes.data_as(_C_DBL_P),
        glass_u8.ctypes.data_as(_C_U8_P),
        n_tris,
        eyes_c.ctypes.data_as(_C_DBL_P),
        n_eyes,
        int(resolution),
        float(near_plane),
        float(near_sq),
        float(tiny_slack),
        target.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return False
    if seen_buf is not None:
        seen[:] = seen_buf.astype(bool)
    return True


class WheelTurnBvh:
    """Reusable native handle for `dsff_wheel_turn_bvh_*` (zero memcmp/copy per query)."""

    __slots__ = ("_handle", "_lib", "n_tris")

    def __init__(self, lib, handle, n_tris: int):
        self._lib = lib
        self._handle = handle
        self.n_tris = n_tris

    @property
    def closed(self) -> bool:
        return not self._handle

    def close(self) -> None:
        h = self._handle
        if h:
            self._handle = None
            self._lib.dsff_wheel_turn_bvh_destroy(h)

    def __del__(self) -> None:
        self.close()

    def query(self, rays: np.ndarray) -> np.ndarray | None:
        if not self._handle:
            return None
        r_c = np.ascontiguousarray(rays, dtype=np.float64)
        if r_c.ndim != 2 or r_c.shape[1] != 5:
            return None
        out = np.empty(len(r_c), dtype=np.float64)
        if len(r_c) == 0:
            return out
        rc = self._lib.dsff_wheel_turn_bvh_query(
            self._handle,
            r_c.ctypes.data_as(_C_DBL_P),
            int(len(r_c)),
            out.ctypes.data_as(_C_DBL_P),
        )
        return out if rc == 0 else None


def wheel_turn_bvh_create(bounds: np.ndarray, triangles: np.ndarray) -> WheelTurnBvh | None:
    """Build a reusable native TurnBvh handle for `(bounds, triangles)`."""
    lib = load()
    if lib is None:
        return None
    b_c = np.ascontiguousarray(bounds, dtype=np.float64)
    t_c = np.ascontiguousarray(triangles, dtype=np.float64)
    n = int(len(t_c))
    if n < 32 or b_c.shape != (2 * n, 4) or t_c.shape != (n, 4, 6):
        return None
    handle = lib.dsff_wheel_turn_bvh_create(
        b_c.ctypes.data_as(_C_DBL_P),
        t_c.ctypes.data_as(_C_DBL_P),
        n,
    )
    return WheelTurnBvh(lib, handle, n) if handle else None


# --- TRACK 2 ---

_SIGNATURES.update(
    {
        "dsff_carbin_decode_pool": (
            [
                _C_U8_P,
                _C_I64,
                _C_I32,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_U8_P,
                _C_U8_P,
                _C_I16_P,
                _C_DBL_P,
            ],
            _C_I32,
        ),
        "dsff_carbin_decode_indices": (
            [_C_U8_P, _C_I64, _C_I32, _C_I32, _C_I32_P],
            _C_I64,
        ),
        "dsff_oodle1_decompress": (
            [_C_U8_P, _C_I64, _C_I64, _C_I64, _C_I64, _C_U8_P],
            _C_I32,
        ),
        "dsff_damage_normal_deltas": (
            [
                _C_U8_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32_P,
                _C_I64,
                _C_I64_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_I64,
                _C_I32,
            ],
            _C_I32,
        ),
        "dsff_pin_weights": (
            [_C_DBL_P, _C_I64, _C_DBL_P, _C_I64, _C_DBL, _C_DBL_P],
            _C_I32,
        ),
        "dsff_exposed_zone_votes": (
            [
                _C_DBL_P,
                _C_I64,
                _C_I32,
                _C_I32_P,
                _C_I32_P,
                _C_I32_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_U8_P,
                _C_DBL_P,
                _C_I64_P,
                _C_I64_P,
                _C_I64_P,
                _C_DBL_P,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_I32_P,
            ],
            _C_I32,
        ),
        "dsff_remap_indices_i32": (
            [_C_I32_P, _C_I64, _C_I32_P, _C_I64, _C_I32, _C_I32, _C_I32_P, _C_I32_P, _C_I32_P],
            _C_I64,
        ),
    }
)


def carbin_decode_pool(
    raw: bytes | memoryview,
    count: int,
    size: int,
    target_min: tuple[float, float, float],
    target_max: tuple[float, float, float],
    offset: tuple[float, float, float],
) -> (
    tuple[
        np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, tuple[float, float, float]
    ]
    | None
):
    """Exact single-pass C++ decoder matching `formats/carbin.py:_decode_pool`."""
    lib = load()
    if lib is None or count < 0 or size not in (28, 32):
        return None
    raw_arr = np.frombuffer(raw, dtype=np.uint8, count=count * size)
    extra_len = size - 24
    pos = np.empty((count, 3), dtype=np.float64)
    nrm = np.empty((count, 3), dtype=np.float64)
    uv0 = np.empty((count, 2), dtype=np.float64)
    uv1 = np.empty((count, 2), dtype=np.float64)
    ao = np.empty(count, dtype=np.uint8)
    extra = np.empty((count, extra_len), dtype=np.uint8)
    quat = np.empty((count, 4), dtype=np.int16)
    pos_step = np.empty(3, dtype=np.float64)
    if count == 0:
        pos_step[:] = 0.0
        return pos, nrm, uv0, uv1, ao, extra, quat, (0.0, 0.0, 0.0)
    tmin = np.asarray(target_min, dtype=np.float64)
    tmax = np.asarray(target_max, dtype=np.float64)
    off = np.asarray(offset, dtype=np.float64)
    rc = lib.dsff_carbin_decode_pool(
        raw_arr.ctypes.data_as(_C_U8_P),
        count,
        size,
        tmin.ctypes.data_as(_C_DBL_P),
        tmax.ctypes.data_as(_C_DBL_P),
        off.ctypes.data_as(_C_DBL_P),
        pos.ctypes.data_as(_C_DBL_P),
        nrm.ctypes.data_as(_C_DBL_P),
        uv0.ctypes.data_as(_C_DBL_P),
        uv1.ctypes.data_as(_C_DBL_P),
        ao.ctypes.data_as(_C_U8_P),
        extra.ctypes.data_as(_C_U8_P),
        quat.ctypes.data_as(_C_I16_P),
        pos_step.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return pos, nrm, uv0, uv1, ao, extra, quat, (float(pos_step[0]), float(pos_step[1]), float(pos_step[2]))


def carbin_decode_indices(
    raw: bytes | memoryview,
    count: int,
    elem_size: int,
    index_type: int,
) -> np.ndarray | None:
    """Exact C++ raw big-endian index buffer -> (T, 3) int32 triangles."""
    lib = load()
    if lib is None or count < 0 or elem_size not in (2, 4) or index_type not in (4, 6):
        return None
    if count < 3:
        return np.empty((0, 3), dtype=np.int32)
    max_tris = (count // 3) if index_type == 4 else (count - 2)
    raw_arr = np.frombuffer(raw, dtype=np.uint8, count=count * elem_size)
    out = np.empty((max_tris, 3), dtype=np.int32)
    n_tris = int(
        lib.dsff_carbin_decode_indices(
            raw_arr.ctypes.data_as(_C_U8_P),
            count,
            elem_size,
            index_type,
            out.ctypes.data_as(_C_I32_P),
        )
    )
    if n_tris < 0:
        return None
    return out if n_tris == max_tris else out[:n_tris]


def oodle1_decompress(data: bytes | memoryview, stop16: int, stop8: int, size: int) -> bytes | None:
    """Exact C++ Oodle1 decompression matching `formats/oodle1.py:decompress`."""
    lib = load()
    if lib is None:
        return None
    if len(data) <= 36 or not (0 <= stop16 <= stop8 <= size):
        raise ValueError("invalid Oodle1 header")
    src = np.frombuffer(data, dtype=np.uint8)
    out = np.empty(size, dtype=np.uint8)
    rc = int(
        lib.dsff_oodle1_decompress(
            src.ctypes.data_as(_C_U8_P),
            int(src.size),
            int(stop16),
            int(stop8),
            int(size),
            out.ctypes.data_as(_C_U8_P) if size > 0 else ctypes.cast(0, _C_U8_P),
        )
    )
    if rc == 0:
        return out.tobytes()
    if rc == -3:
        raise ValueError("truncated Oodle1 stream")
    if rc == -2:
        raise ValueError("invalid Oodle1 stream")
    return None


def gr2_bind_rig(
    parents: np.ndarray,
    is_const: np.ndarray,
    const_mats: np.ndarray,
    knot_offs: np.ndarray,
    ctrl_offs: np.ndarray,
    knots: np.ndarray,
    controls: np.ndarray,
    basis: np.ndarray,
    basis_inv: np.ndarray,
    mesh_bone_idx: np.ndarray,
    inverse_world: np.ndarray,
) -> tuple | None:
    """Pre-bind ctypes pointers for repeated `dsff_gr2_deltas` calls on a packed rig."""
    lib = load()
    if lib is None:
        return None
    return (
        lib,
        lib.dsff_gr2_deltas,
        int(parents.shape[0]),
        int(mesh_bone_idx.shape[0]),
        parents.ctypes.data_as(_C_I32_P),
        is_const.ctypes.data_as(_C_U8_P),
        const_mats.ctypes.data_as(_C_DBL_P),
        knot_offs.ctypes.data_as(_C_I32_P),
        ctrl_offs.ctypes.data_as(_C_I32_P),
        knots.ctypes.data_as(_C_DBL_P) if knots.size else ctypes.cast(0, _C_DBL_P),
        controls.ctypes.data_as(_C_DBL_P) if controls.size else ctypes.cast(0, _C_DBL_P),
        basis.ctypes.data_as(_C_DBL_P),
        basis_inv.ctypes.data_as(_C_DBL_P),
        mesh_bone_idx.ctypes.data_as(_C_I32_P),
        inverse_world.ctypes.data_as(_C_DBL_P),
        (
            parents,
            is_const,
            const_mats,
            knot_offs,
            ctrl_offs,
            knots,
            controls,
            basis,
            basis_inv,
            mesh_bone_idx,
            inverse_world,
        ),
    )


def gr2_deltas_bound(bound: tuple, time: float) -> np.ndarray | None:
    """Fast `dsff_gr2_deltas` call using pre-bound rig pointers (1 ctypes cast per call)."""
    lib = load()
    if lib is None or lib is not bound[0]:
        return None
    n_mesh = bound[3]
    out = np.empty((n_mesh, 4, 4), dtype=np.float64)
    if n_mesh == 0:
        return out
    rc = bound[1](
        bound[2],
        bound[4],
        bound[5],
        bound[6],
        bound[7],
        bound[8],
        bound[9],
        bound[10],
        bound[11],
        bound[12],
        n_mesh,
        bound[13],
        bound[14],
        float(time),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def damage_normal_deltas(
    buf: bytearray,
    stride: int,
    o5: int,
    tri_loc: np.ndarray,
    v_arr: np.ndarray,
    pos_arr: np.ndarray,
    dmg_arr: np.ndarray,
    *,
    same_pos: bool,
) -> bool:
    """Exact C++ replacement for `convert/damage/plan.py:_write_normal_deltas`."""
    lib = load()
    if lib is None:
        return False
    nv = int(len(v_arr))
    if nv == 0:
        return True
    u8 = np.frombuffer(buf, dtype=np.uint8)
    tl_c = np.ascontiguousarray(tri_loc, dtype=np.int32).reshape(-1, 3)
    va_c = np.ascontiguousarray(v_arr, dtype=np.int64)
    pos_c = np.ascontiguousarray(pos_arr, dtype=np.float64).reshape(nv, 3)
    dmg_c = pos_c if same_pos else np.ascontiguousarray(dmg_arr, dtype=np.float64).reshape(nv, 3)
    rc = int(
        lib.dsff_damage_normal_deltas(
            u8.ctypes.data_as(_C_U8_P),
            int(u8.size),
            int(stride),
            int(o5),
            tl_c.ctypes.data_as(_C_I32_P) if len(tl_c) else ctypes.cast(0, _C_I32_P),
            int(len(tl_c)),
            va_c.ctypes.data_as(_C_I64_P),
            pos_c.ctypes.data_as(_C_DBL_P),
            dmg_c.ctypes.data_as(_C_DBL_P),
            nv,
            1 if same_pos else 0,
        )
    )
    return rc == 0


def pin_weights(pts: np.ndarray, queries: np.ndarray, seam_reach: float) -> np.ndarray | None:
    """Exact C++ spatial-grid + SSE2 replacement for `DamagePlan._pin_weights_batch`."""
    lib = load()
    if lib is None:
        return None
    n_q = int(len(queries))
    out = np.empty(n_q, dtype=np.float64)
    if n_q == 0:
        return out
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(n_q, 3)
    rc = int(
        lib.dsff_pin_weights(
            pts_c.ctypes.data_as(_C_DBL_P) if len(pts_c) else ctypes.cast(0, _C_DBL_P),
            int(len(pts_c)),
            q_c.ctypes.data_as(_C_DBL_P),
            n_q,
            float(seam_reach),
            out.ctypes.data_as(_C_DBL_P),
        )
    )
    return out if rc == 0 else None


def exposed_zone_votes(
    tris: np.ndarray,
    z_axis: np.ndarray,
    z_across0: np.ndarray,
    z_across1: np.ndarray,
    z_sign: np.ndarray,
    z_clearance: np.ndarray,
    z_has_reach: np.ndarray,
    z_reach: np.ndarray,
    z_off: np.ndarray,
    z_len: np.ndarray,
    cell_codes: np.ndarray,
    cell_d0: np.ndarray,
    bay_cell: float,
    zone_step: float,
    zone_share: float,
) -> np.ndarray | None:
    """Exact C++ replacement for `convert/damage/exposed.py:zone_votes`."""
    lib = load()
    if lib is None:
        return None
    tris_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    n_tris = int(len(tris_c))
    out = np.empty(n_tris, dtype=np.int32)
    if n_tris == 0:
        return out
    n_zones = int(len(z_axis))
    rc = int(
        lib.dsff_exposed_zone_votes(
            tris_c.ctypes.data_as(_C_DBL_P),
            n_tris,
            n_zones,
            z_axis.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_across0.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_across1.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_sign.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_clearance.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_has_reach.ctypes.data_as(_C_U8_P) if n_zones else ctypes.cast(0, _C_U8_P),
            z_reach.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_off.ctypes.data_as(_C_I64_P) if n_zones else ctypes.cast(0, _C_I64_P),
            z_len.ctypes.data_as(_C_I64_P) if n_zones else ctypes.cast(0, _C_I64_P),
            cell_codes.ctypes.data_as(_C_I64_P) if len(cell_codes) else ctypes.cast(0, _C_I64_P),
            cell_d0.ctypes.data_as(_C_DBL_P) if len(cell_d0) else ctypes.cast(0, _C_DBL_P),
            float(bay_cell),
            float(zone_step),
            float(zone_share),
            out.ctypes.data_as(_C_I32_P),
        )
    )
    return out if rc == 0 else None


def remap_indices_i32(
    remap: np.ndarray,
    flat_i: np.ndarray,
    cur_verts: int,
    max_verts: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | int | None:
    """Single-pass C++ first-occurrence vertex remapping. Returns (out_idx, new_i, first_pos),
    -3 on merge overflow, or None when accel is unavailable."""
    lib = load()
    if lib is None:
        return None
    flat_c = (
        flat_i
        if (flat_i.dtype == np.int32 and flat_i.flags.c_contiguous)
        else np.ascontiguousarray(flat_i, dtype=np.int32)
    )
    n_flat = int(len(flat_c))
    out_idx = np.empty(n_flat, dtype=np.int32)
    if n_flat == 0:
        empty = np.empty(0, dtype=np.int32)
        return out_idx, empty, empty
    max_new = min(n_flat, int(len(remap)))
    out_new = np.empty(max_new, dtype=np.int32)
    out_first = np.empty(max_new, dtype=np.int32)
    n_new = int(
        lib.dsff_remap_indices_i32(
            remap.ctypes.data_as(_C_I32_P),
            int(len(remap)),
            flat_c.ctypes.data_as(_C_I32_P),
            n_flat,
            int(cur_verts),
            int(max_verts),
            out_idx.ctypes.data_as(_C_I32_P),
            out_new.ctypes.data_as(_C_I32_P),
            out_first.ctypes.data_as(_C_I32_P),
        )
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    return out_idx, out_new[:n_new], out_first[:n_new]


# --- TRACK 3 ---


def atlas_render_block(
    texels_in: np.ndarray,
    src_x0: int,
    src_y0: int,
    dst_w: int,
    dst_h: int,
    pad: int,
    scale: float,
    mode: int,
    *,
    is_nodamage: bool = False,
    lift_floor: float = 0.0,
    tone: tuple[float, float] | None = None,
    plain_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
    pwl_lut: np.ndarray | None = None,
    cutout_rgba: tuple[int, int, int, int] | None = None,
    dst_out: np.ndarray | None = None,
    dst_x: int = 0,
    dst_y: int = 0,
    need_cut_mask: bool = False,
) -> tuple[np.ndarray, np.ndarray | None] | None:
    """Exact tiled C++17+SSE2 atlas block renderer matching `dsf_materials._render_block` +
    `_convert_texels_batch` (+ optional cutout fill). When `dst_out` is provided, writes
    directly into `dst_out[dst_y:dst_y+dst_h, dst_x:dst_x+dst_w]` without intermediate copies."""
    lib = load()
    if lib is None or dst_w <= 0 or dst_h <= 0:
        return None
    src = (
        texels_in
        if (texels_in.dtype == np.uint8 and texels_in.flags.c_contiguous and texels_in.ndim == 3)
        else np.ascontiguousarray(texels_in, dtype=np.uint8)
    )
    sh, sw = int(src.shape[0]), int(src.shape[1])
    if dst_out is not None:
        if (
            dst_out.dtype != np.uint8
            or dst_out.ndim != 3
            or dst_out.shape[2] != 4
            or not dst_out.flags.c_contiguous
            or dst_x < 0
            or dst_y < 0
            or dst_x + dst_w > dst_out.shape[1]
            or dst_y + dst_h > dst_out.shape[0]
        ):
            return None
        dst_stride = int(dst_out.shape[1])
        dst_view = dst_out[dst_y : dst_y + dst_h, dst_x : dst_x + dst_w]
        dst_ptr = ctypes.cast(dst_view.ctypes.data, _C_U8_P)
        ret_block = dst_view
    else:
        ret_block = np.empty((dst_h, dst_w, 4), dtype=np.uint8)
        dst_stride = dst_w
        dst_ptr = ret_block.ctypes.data_as(_C_U8_P)
    cut_mask = np.empty((dst_h, dst_w), dtype=np.uint8) if need_cut_mask else None
    plain_arr = np.array(plain_rgba, dtype=np.uint8)
    cut_arr = np.array(cutout_rgba, dtype=np.uint8) if cutout_rgba is not None else None
    lut_c = (
        None
        if pwl_lut is None
        else (
            pwl_lut
            if (pwl_lut.dtype == np.uint8 and pwl_lut.flags.c_contiguous)
            else np.ascontiguousarray(pwl_lut, dtype=np.uint8)
        )
    )
    rc = lib.dsff_atlas_render_block(
        src.ctypes.data_as(_C_U8_P),
        sw,
        sh,
        int(src_x0),
        int(src_y0),
        int(dst_w),
        int(dst_h),
        int(pad),
        float(scale),
        int(mode),
        1 if is_nodamage else 0,
        float(lift_floor),
        1 if tone is not None else 0,
        float(tone[0]) if tone is not None else 1.0,
        float(tone[1]) if tone is not None else 1.0,
        plain_arr.ctypes.data_as(_C_U8_P),
        lut_c.ctypes.data_as(_C_U8_P) if lut_c is not None else ctypes.cast(0, _C_U8_P),
        1 if cut_arr is not None else 0,
        cut_arr.ctypes.data_as(_C_U8_P) if cut_arr is not None else ctypes.cast(0, _C_U8_P),
        dst_ptr,
        dst_stride,
        cut_mask.ctypes.data_as(_C_U8_P) if cut_mask is not None else ctypes.cast(0, _C_U8_P),
    )
    if rc != 0:
        return None
    return ret_block, (cut_mask.view(bool) if cut_mask is not None else None)


def dds_encode_mips(
    rgba,
    width: int,
    height: int,
    mips: int,
    *,
    is_dxt5: bool = True,
    skip_mip0_alpha: bool = False,
) -> tuple[int, bytes] | None:
    """Fused C++17+SSE2 mip-chain DXT1/DXT5 encoder matching `formats/dds.py:dds_file`."""
    lib = load()
    if lib is None or width < 4 or height < 4 or (width & 3) or (height & 3) or mips < 1:
        return None
    bpb = 16 if is_dxt5 else 8
    w, h = int(width), int(height)
    total = 0
    actual = 0
    for n in range(mips):
        if (w & 3) or (h & 3):
            return None
        total += (w // 4) * (h // 4) * bpb
        actual = n + 1
        if n + 1 < mips:
            w, h = w // 2, h // 2
            if w < 4 or h < 4:
                break
    if isinstance(rgba, np.ndarray):
        src = (
            rgba if (rgba.dtype == np.uint8 and rgba.flags.c_contiguous) else np.ascontiguousarray(rgba, dtype=np.uint8)
        )
        if src.nbytes < width * height * 4:
            return None
    else:
        src = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4)
    out = np.empty(total, dtype=np.uint8)
    rc = lib.dsff_dds_encode_mips(
        src.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        actual,
        1 if is_dxt5 else 0,
        1 if skip_mip0_alpha else 0,
        out.ctypes.data_as(_C_U8_P),
    )
    if rc != actual:
        return None
    return actual, out.tobytes()


def dash_static_detail(
    base: np.ndarray,
    ev_step0: np.ndarray,
    shown: np.ndarray,
    k: np.ndarray,
    detail_thresh: float,
) -> np.ndarray | None:
    """Exact fused C++17+SSE2 kernel for `digital_dash.static_detail`."""
    lib = load()
    if lib is None or base.ndim != 3 or base.shape[2] < 3:
        return None
    h, w, base_ch = int(base.shape[0]), int(base.shape[1]), int(base.shape[2])
    if ev_step0.shape != (h, w) or shown.shape != (h, w):
        return None
    base_c = base if (base.dtype == np.float32 and base.flags.c_contiguous) else np.ascontiguousarray(base, np.float32)
    ev_c = (
        ev_step0
        if (ev_step0.dtype == np.int32 and ev_step0.flags.c_contiguous)
        else np.ascontiguousarray(ev_step0, np.int32)
    )
    sh_c = np.ascontiguousarray(shown, dtype=np.uint8)
    k_c = k if (k.dtype == np.float32 and k.flags.c_contiguous) else np.ascontiguousarray(k, np.float32)
    out = np.empty((h, w), dtype=np.uint8)
    rc = lib.dsff_dash_static_detail(
        base_c.ctypes.data_as(_C_FLT_P),
        h,
        w,
        base_ch,
        ev_c.ctypes.data_as(_C_I32_P),
        sh_c.ctypes.data_as(_C_U8_P),
        k_c.ctypes.data_as(_C_FLT_P),
        int(k_c.size),
        float(detail_thresh),
        out.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out.view(bool)


def dash_partition_component(
    tri_rt: np.ndarray,
    tri_p3: np.ndarray,
    coef: np.ndarray,
    towards_eye: np.ndarray,
    fs_tris: np.ndarray,
    fs_offs: np.ndarray,
    fn_tris: np.ndarray,
    fn_offs: np.ndarray,
    dig_boxes: np.ndarray,
    seg_pts: np.ndarray,
    seg_poly_offs: np.ndarray,
    seg_uv_idx: np.ndarray,
    row_ys: np.ndarray,
    row_offs: np.ndarray,
    run_xs: np.ndarray,
    run_uv_idx: np.ndarray,
    cell_px: int,
    *,
    is_planar: bool,
):
    """Exact C++17 translation of `digital_dash._partition_component` + `_insert_tjunctions` + 3D lifting."""
    lib = load()
    if lib is None:
        return None
    tri_rt_c = np.ascontiguousarray(tri_rt, dtype=np.float64)
    tri_p3_c = np.ascontiguousarray(tri_p3, dtype=np.float64)
    coef_c = np.ascontiguousarray(coef, dtype=np.float64)
    te_c = np.ascontiguousarray(towards_eye, dtype=np.float64)
    fs_t_c = np.ascontiguousarray(fs_tris, dtype=np.float64)
    fs_o_c = np.ascontiguousarray(fs_offs, dtype=np.int32)
    fn_t_c = np.ascontiguousarray(fn_tris, dtype=np.float64)
    fn_o_c = np.ascontiguousarray(fn_offs, dtype=np.int32)
    dig_c = np.ascontiguousarray(dig_boxes, dtype=np.float64)
    seg_p_c = np.ascontiguousarray(seg_pts, dtype=np.float64)
    seg_o_c = np.ascontiguousarray(seg_poly_offs, dtype=np.int32)
    seg_u_c = np.ascontiguousarray(seg_uv_idx, dtype=np.int32)
    ry_c = np.ascontiguousarray(row_ys, dtype=np.float64)
    ro_c = np.ascontiguousarray(row_offs, dtype=np.int32)
    rx_c = np.ascontiguousarray(run_xs, dtype=np.float64)
    ru_c = np.ascontiguousarray(run_uv_idx, dtype=np.int32)

    null_d = ctypes.cast(0, _C_DBL_P)
    null_i = ctypes.cast(0, _C_I32_P)
    po_p, pk_p, pi_p, pf_p, p2_p, p3_p = (
        _C_VOID_P(),
        _C_VOID_P(),
        _C_VOID_P(),
        _C_VOID_P(),
        _C_VOID_P(),
        _C_VOID_P(),
    )
    try:
        n_pieces = lib.dsff_dash_partition_component(
            tri_rt_c.ctypes.data_as(_C_DBL_P) if tri_rt_c.size else null_d,
            tri_p3_c.ctypes.data_as(_C_DBL_P) if tri_p3_c.size else null_d,
            int(tri_rt_c.shape[0]),
            1 if is_planar else 0,
            coef_c.ctypes.data_as(_C_DBL_P),
            te_c.ctypes.data_as(_C_DBL_P),
            fs_t_c.ctypes.data_as(_C_DBL_P) if fs_t_c.size else null_d,
            fs_o_c.ctypes.data_as(_C_I32_P),
            max(0, int(fs_o_c.size) - 1),
            fn_t_c.ctypes.data_as(_C_DBL_P) if fn_t_c.size else null_d,
            fn_o_c.ctypes.data_as(_C_I32_P),
            max(0, int(fn_o_c.size) - 1),
            dig_c.ctypes.data_as(_C_DBL_P) if dig_c.size else null_d,
            int(dig_c.shape[0]),
            seg_p_c.ctypes.data_as(_C_DBL_P) if seg_p_c.size else null_d,
            seg_o_c.ctypes.data_as(_C_I32_P),
            seg_u_c.ctypes.data_as(_C_I32_P) if seg_u_c.size else null_i,
            max(0, int(seg_o_c.size) - 1),
            ry_c.ctypes.data_as(_C_DBL_P) if ry_c.size else null_d,
            ro_c.ctypes.data_as(_C_I32_P),
            max(0, int(ro_c.size) - 1),
            rx_c.ctypes.data_as(_C_DBL_P) if rx_c.size else null_d,
            ru_c.ctypes.data_as(_C_I32_P) if ru_c.size else null_i,
            int(cell_px),
            ctypes.byref(po_p),
            ctypes.byref(pk_p),
            ctypes.byref(pi_p),
            ctypes.byref(pf_p),
            ctypes.byref(p2_p),
            ctypes.byref(p3_p),
        )
        if n_pieces < 0:
            if n_pieces == -1:
                raise MemoryError("dsff_dash_partition_component allocation failed")
            return None
        poly_offs = _take_array(po_p.value or 0, int(n_pieces) + 1, np.int32)
        total_v = int(poly_offs[-1]) if len(poly_offs) else 0
        piece_kind = _take_array(pk_p.value or 0, int(n_pieces), np.int32)
        piece_idx = _take_array(pi_p.value or 0, int(n_pieces), np.int32)
        piece_flip = _take_array(pf_p.value or 0, int(n_pieces), np.uint8)
        pts_2d = _take_array(p2_p.value or 0, total_v * 2, np.float64).reshape(total_v, 2)
        pts_3d = _take_array(p3_p.value or 0, total_v * 3, np.float64).reshape(total_v, 3)
    finally:
        for p in (po_p, pk_p, pi_p, pf_p, p2_p, p3_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return poly_offs, piece_kind, piece_idx, piece_flip, pts_2d, pts_3d


def dash_luminance_stats(base_img: np.ndarray, shown: np.ndarray, scale: int) -> tuple[float, float] | None:
    """Exact mean & 95th-percentile luminance over `shown` pixels without allocating repeated masks."""
    lib = load()
    if lib is None or base_img.ndim != 3 or base_img.shape[2] < 3 or shown.ndim != 2 or scale <= 0:
        return None
    img_c = (
        base_img
        if (base_img.dtype == np.uint8 and base_img.flags.c_contiguous)
        else np.ascontiguousarray(base_img, dtype=np.uint8)
    )
    sh_c = np.ascontiguousarray(shown, dtype=np.uint8)
    mean_v = ctypes.c_double(0.0)
    p95_v = ctypes.c_double(0.0)
    cnt = lib.dsff_dash_luminance_stats(
        img_c.ctypes.data_as(_C_U8_P),
        int(img_c.shape[0]),
        int(img_c.shape[1]),
        int(img_c.shape[2]),
        sh_c.ctypes.data_as(_C_U8_P),
        int(sh_c.shape[0]),
        int(sh_c.shape[1]),
        int(scale),
        ctypes.byref(mean_v),
        ctypes.byref(p95_v),
    )
    if cnt < 0:
        return None
    if cnt == 0:
        return None
    return float(mean_v.value), float(p95_v.value)


# --- TRACK 4 ---

_SIGNATURES.update(
    {
        "dsff_image_resize": ([_C_U8_P, _C_I32, _C_I32, _C_I32, _C_I32, _C_U8_P], _C_I32),
        "dsff_fit_vanilla_silhouette": (
            [
                _C_FLT_P,
                _C_I64,
                _C_DBL_P,
                _C_DBL_P,
                _C_U8_P,
                _C_U8_P,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL_P,
                _C_U8_P,
            ],
            _C_I32,
        ),
        "dsff_car_render_to_rgba": (
            [
                _C_FLT_P,
                _C_FLT_P,
                _C_I64_P,
                _C_I64,
                _C_I64,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_I32,
                _C_U8_P,
            ],
            _C_I32,
        ),
        "dsff_glass_pieces": ([_C_DBL_P, _C_I64, _C_DBL, _C_I32_P, _C_I32_P], _C_I32),
        "dsff_glass_bin_pane": (
            [
                _C_DBL_P,
                _C_I64,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_I32_P,
                _C_I32_P,
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                _C_I64_P,
                ctypes.POINTER(_C_VOID_P),
                _C_I64_P,
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                _C_I64_P,
                ctypes.POINTER(_C_VOID_P),
                _C_I64_P,
            ],
            _C_I32,
        ),
        "dsff_glass_window_rim": (
            [
                _C_DBL_P,
                _C_I64,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL,
                _C_I32,
                _C_I32_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
            ],
            _C_I32,
        ),
        "dsff_glass_donor_pieces": (
            [
                _C_DBL_P,
                _C_I64,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL,
                ctypes.POINTER(_C_VOID_P),
            ],
            _C_I64,
        ),
    }
)


def _load_track4() -> ctypes.CDLL | None:
    return load()


def image_resize(src_rgba: np.ndarray, out_w: int, out_h: int) -> np.ndarray | None:
    """Exact C++ sparse separable float64 box resize matching `gui_assets.Image.resize`."""
    lib = _load_track4()
    if lib is None:
        return None
    src_c = np.ascontiguousarray(src_rgba, dtype=np.uint8)
    if src_c.ndim != 3 or src_c.shape[2] != 4 or out_w <= 0 or out_h <= 0:
        return None
    in_h, in_w = int(src_c.shape[0]), int(src_c.shape[1])
    out = np.empty((int(out_h), int(out_w), 4), dtype=np.uint8)
    rc = lib.dsff_image_resize(
        src_c.ctypes.data_as(_C_U8_P),
        in_h,
        in_w,
        int(out_h),
        int(out_w),
        out.ctypes.data_as(_C_U8_P),
    )
    return out if rc == 0 else None


def fit_vanilla_silhouette(
    pos: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    obs_car: np.ndarray,
    obs_valid: np.ndarray,
    seed: tuple[int, int, int, int],
) -> tuple[float, np.ndarray] | None:
    """Exact C++ full silhouette fit matching `gui_assets._fit_vanilla_silhouette`."""
    lib = _load_track4()
    if lib is None:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3):
        return None
    lo_c = np.ascontiguousarray(lo, dtype=np.float64).ravel()
    hi_c = np.ascontiguousarray(hi, dtype=np.float64).ravel()
    if lo_c.shape != (3,) or hi_c.shape != (3,):
        return None
    oc_c = (
        obs_car.view(np.uint8)
        if (obs_car.dtype == np.bool_ and obs_car.flags.c_contiguous)
        else np.ascontiguousarray(obs_car, dtype=np.uint8)
    )
    ov_c = (
        obs_valid.view(np.uint8)
        if (obs_valid.dtype == np.bool_ and obs_valid.flags.c_contiguous)
        else np.ascontiguousarray(obs_valid, dtype=np.uint8)
    )
    if oc_c.ndim != 2 or ov_c.shape != oc_c.shape:
        return None
    out_h, out_w = int(oc_c.shape[0]), int(oc_c.shape[1])
    placed = np.empty((out_h, out_w), dtype=np.uint8)
    iou = _C_DBL(0.0)
    n_tris = int(pos_c.shape[0])
    rc = lib.dsff_fit_vanilla_silhouette(
        pos_c.ctypes.data_as(_C_FLT_P) if n_tris else ctypes.cast(0, _C_FLT_P),
        n_tris,
        lo_c.ctypes.data_as(_C_DBL_P),
        hi_c.ctypes.data_as(_C_DBL_P),
        oc_c.ctypes.data_as(_C_U8_P),
        ov_c.ctypes.data_as(_C_U8_P),
        out_h,
        out_w,
        int(seed[1]),
        int(seed[2]),
        int(seed[3]),
        ctypes.byref(iou),
        placed.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return float(iou.value), placed.view(np.bool_)


def car_render_to_rgba(
    colour: np.ndarray,
    alpha: np.ndarray,
    width: int,
    height: int,
    tint: tuple[float, float, float],
    gamma: float,
    exposure_mul: float,
    *,
    use_tint_gamma: bool,
    active: np.ndarray | None = None,
) -> np.ndarray | None:
    """Fused display + sRGB + uint8 conversion matching `car_render.to_rgba` (exposure is None)."""
    lib = _load_track4()
    if lib is None:
        return None
    col_c = np.ascontiguousarray(colour, dtype=np.float32)
    alp_c = np.ascontiguousarray(alpha, dtype=np.float32).ravel()
    size = int(width) * int(height)
    if col_c.shape != (size, 3) or alp_c.shape != (size,):
        return None
    if active is not None:
        act_c = np.ascontiguousarray(active, dtype=np.int64).ravel()
        if act_c.size == 0:
            return np.zeros((int(height), int(width), 4), dtype=np.uint8)
        act_p = act_c.ctypes.data_as(_C_I64_P)
        n_act = int(act_c.size)
    else:
        act_c = None
        act_p = ctypes.cast(0, _C_I64_P)
        n_act = 0
    out = np.empty((int(height), int(width), 4), dtype=np.uint8)
    rc = lib.dsff_car_render_to_rgba(
        col_c.ctypes.data_as(_C_FLT_P),
        alp_c.ctypes.data_as(_C_FLT_P),
        act_p,
        n_act,
        size,
        float(tint[0]),
        float(tint[1]),
        float(tint[2]),
        float(gamma),
        float(exposure_mul),
        1 if use_tint_gamma else 0,
        out.ctypes.data_as(_C_U8_P),
    )
    return out if rc == 0 else None


def glass_pieces(tris: np.ndarray, step: float) -> tuple[np.ndarray, int] | None:
    """Exact C++ piece clustering matching `convert/glass.py:_pieces`."""
    lib = _load_track4()
    if lib is None:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3):
        return None
    n_tris = int(t_c.shape[0])
    gids = np.empty(n_tris, dtype=np.int32)
    n_groups = _C_I32(0)
    rc = lib.dsff_glass_pieces(
        t_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        float(step),
        gids.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P),
        ctypes.byref(n_groups),
    )
    if rc != 0:
        return None
    return gids, int(n_groups.value)


def glass_bin_pane(tri_q: np.ndarray, s0: float, t0: float, cell: float):
    """Exact C++ pane binning matching `convert/glass.py:_bin_pane_csr` (returns NumPy int32 CSR arrays)."""
    lib = _load_track4()
    if lib is None:
        return None
    q_c = np.ascontiguousarray(tri_q, dtype=np.float64)
    if q_c.ndim != 3 or q_c.shape[1:] != (3, 2) or q_c.shape[0] == 0:
        return None
    gw = _C_I32(0)
    gh = _C_I32(0)
    t_s = _C_VOID_P()
    t_e = _C_VOID_P()
    t_t = _C_VOID_P()
    t_tl = _C_I64(0)
    t_f = _C_VOID_P()
    t_ol = _C_I64(0)
    c_s = _C_VOID_P()
    c_e = _C_VOID_P()
    c_t = _C_VOID_P()
    c_tl = _C_I64(0)
    c_f = _C_VOID_P()
    c_ol = _C_I64(0)
    rc = lib.dsff_glass_bin_pane(
        q_c.ctypes.data_as(_C_DBL_P),
        int(q_c.shape[0]),
        float(s0),
        float(t0),
        float(cell),
        ctypes.byref(gw),
        ctypes.byref(gh),
        ctypes.byref(t_s),
        ctypes.byref(t_e),
        ctypes.byref(t_t),
        ctypes.byref(t_tl),
        ctypes.byref(t_f),
        ctypes.byref(t_ol),
        ctypes.byref(c_s),
        ctypes.byref(c_e),
        ctypes.byref(c_t),
        ctypes.byref(c_tl),
        ctypes.byref(c_f),
        ctypes.byref(c_ol),
    )
    try:
        if rc != 0:
            return None
        gwi, ghi = int(gw.value), int(gh.value)
        total = gwi * ghi
        t_starts = _take_array(t_s.value or 0, total, np.int32)
        t_ends = _take_array(t_e.value or 0, total, np.int32)
        t_tris = _take_array(t_t.value or 0, int(t_tl.value), np.int32)
        t_flat = _take_array(t_f.value or 0, int(t_ol.value), np.int32)
        c_starts = _take_array(c_s.value or 0, total, np.int32)
        c_ends = _take_array(c_e.value or 0, total, np.int32)
        c_tris = _take_array(c_t.value or 0, int(c_tl.value), np.int32)
        c_flat = _take_array(c_f.value or 0, int(c_ol.value), np.int32)
        return (gwi - 1, ghi - 1), gwi, ghi, (t_starts, t_ends, t_tris, t_flat), (c_starts, c_ends, c_tris, c_flat)
    finally:
        for ptr in (t_s, t_e, t_t, t_f, c_s, c_e, c_t, c_f):
            if ptr.value:
                lib.dsff_accel_free(ptr.value)


def glass_window_rim(
    pts: np.ndarray, a_axis, b_axis, cell: float, rim_bins: int
) -> tuple[bool, tuple[float, float], tuple[float, float], list[float]] | None:
    """Direct C++ window rim extraction matching `_Rim(_Pane(pts, a_axis, b_axis, outward))`."""
    lib = _load_track4()
    if lib is None:
        return None
    p_c = np.ascontiguousarray(pts, dtype=np.float64)
    if p_c.ndim != 3 or p_c.shape[1:] != (3, 3):
        return None
    a_c = np.ascontiguousarray(a_axis, dtype=np.float64).ravel()
    b_c = np.ascontiguousarray(b_axis, dtype=np.float64).ravel()
    if a_c.shape != (3,) or b_c.shape != (3,):
        return None
    has_rim = _C_I32(0)
    centre = np.empty(2, dtype=np.float64)
    half = np.empty(2, dtype=np.float64)
    reach = np.empty(int(rim_bins), dtype=np.float64)
    n_tris = int(p_c.shape[0])
    rc = lib.dsff_glass_window_rim(
        p_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        a_c.ctypes.data_as(_C_DBL_P),
        b_c.ctypes.data_as(_C_DBL_P),
        float(cell),
        int(rim_bins),
        ctypes.byref(has_rim),
        centre.ctypes.data_as(_C_DBL_P),
        half.ctypes.data_as(_C_DBL_P),
        reach.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    if not has_rim.value:
        return False, (0.0, 0.0), (0.0, 0.0), []
    return True, (float(centre[0]), float(centre[1])), (float(half[0]), float(half[1])), reach.tolist()


def glass_donor_pieces(tris: np.ndarray, a_axis, b_axis, step: float) -> list[tuple[float, float, int, float]] | None:
    """Direct C++ donor piece stats matching `glass.donor_set`."""
    lib = _load_track4()
    if lib is None:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3):
        return None
    a_c = np.ascontiguousarray(a_axis, dtype=np.float64).ravel()
    b_c = np.ascontiguousarray(b_axis, dtype=np.float64).ravel()
    if a_c.shape != (3,) or b_c.shape != (3,):
        return None
    stats_p = _C_VOID_P()
    n_tris = int(t_c.shape[0])
    n_pcs = lib.dsff_glass_donor_pieces(
        t_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        a_c.ctypes.data_as(_C_DBL_P),
        b_c.ctypes.data_as(_C_DBL_P),
        float(step),
        ctypes.byref(stats_p),
    )
    try:
        if n_pcs < 0:
            return None
        if n_pcs == 0:
            return []
        arr = _take_array(stats_p.value or 0, int(n_pcs) * 4, np.float64).reshape(int(n_pcs), 4)
        return [(float(r[0]), float(r[1]), int(r[2]), float(r[3])) for r in arr.tolist()]
    finally:
        if stats_p.value:
            lib.dsff_accel_free(stats_p.value)


# --- WAVE2 TRACK 2 ---

_SIGNATURES.update(
    {
        "dsff_exposed_zone_map": (
            [
                _C_DBL_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL,
                _C_I32,
                _C_DBL,
                _C_DBL,
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
                ctypes.POINTER(_C_VOID_P),
            ],
            _C_I64,
        ),
        "dsff_remap_sub_local": (
            [
                _C_VOID_P,
                _C_I64,
                _C_I64,
                _C_VOID_P,
                _C_VOID_P,
                _C_I32,
                _C_I32,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
            ],
            _C_I64,
        ),
        "dsff_remap_sub_multi": (
            [
                ctypes.POINTER(_C_VOID_P),
                _C_I32,
                _C_I64,
                _C_I32_P,
                _C_I32_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32_P,
                _C_I32_P,
                _C_I32_P,
                _C_I32_P,
            ],
            _C_I64,
        ),
        "dsff_encode_sub_vertices": (
            [
                _C_I32,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_VOID_P,
                _C_I64,
                _C_I32,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I32,
                _C_VOID_P,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_VOID_P,
            ],
            _C_I32,
        ),
        "dsff_tyre_uvs": (
            [
                _C_DBL_P,
                _C_I64,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL_P,
                _C_I32,
                _C_DBL_P,
                _C_I32,
                _C_DBL_P,
                _C_DBL_P,
                _C_DBL_P,
                _C_I64_P,
            ],
            _C_I32,
        ),
        "dsff_uv1_lookup_direct": (
            [
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
            ],
            _C_I32,
        ),
        "dsff_damage_disp_handle": (
            [
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I64,
                _C_VOID_P,
                _C_I64,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_I32,
                _C_VOID_P,
                _C_VOID_P,
            ],
            _C_I32,
        ),
        "dsff_pin_grid_create": ([_C_VOID_P, _C_I64, _C_DBL], _C_VOID_P),
        "dsff_pin_grid_query": ([_C_VOID_P, _C_VOID_P, _C_I64, _C_VOID_P], _C_I32),
        "dsff_pin_grid_destroy": ([_C_VOID_P], None),
        "dsff_seam_group_packed": ([_C_VOID_P, _C_VOID_P, _C_I64, _C_DBL, _C_VOID_P], _C_I32),
        "dsff_damage_expose": (
            [
                _C_VOID_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_VOID_P,
                _C_I64,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I32,
                _C_VOID_P,
                _C_DBL,
                _C_VOID_P,
                _C_VOID_P,
                _C_VOID_P,
                _C_I32,
                _C_DBL,
                _C_VOID_P,
            ],
            _C_I32,
        ),
        "dsff_part_components": ([_C_VOID_P, _C_I64, _C_I64, _C_VOID_P], _C_I32),
    }
)

# --- WAVE2 TRACK 3 ---

_SIGNATURES.update(
    {
        "dsff_ima_encode_many": ([_C_I32_P, _C_I64, _C_I64_P, _C_I64, _C_I32, _C_U8_P], _C_I32),
        "dsff_dash_triangles_blend": (
            [
                _C_FLT_P,
                _C_FLT_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL_P,
                _C_DBL_P,
                _C_I64,
                _C_DBL_P,
                _C_DBL_P,
                _C_I64,
                _C_U8_P,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_FLT,
            ],
            _C_I32,
        ),
        "dsff_dash_quad_blend_direct": (
            [
                _C_FLT_P,
                _C_FLT_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_FLT,
                _C_I32,
                _C_I32,
                _C_FLT_P,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_DBL,
                _C_I32_P,
                _C_I32_P,
            ],
            _C_I32,
        ),
        "dsff_dash_write_image_ss2_lut": (
            [
                _C_FLT_P,
                _C_I64,
                _C_FLT_P,
                _C_I64,
                _C_U8_P,
                _C_I64,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_U8_P,
                _C_I32,
            ],
            _C_I32,
        ),
        "dsff_wheel_paint_scale_apply": (
            [_C_U8_P, _C_I32, _C_I32, _C_I16_P, _C_U8_P, _C_I32],
            _C_I32,
        ),
        "dsff_dash_blur_roi": (
            [
                _C_FLT_P,
                _C_I64,
                _C_FLT_P,
                _C_I64,
                _C_I32,
                _C_FLT_P,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_I32,
                _C_FLT_P,
            ],
            _C_I32,
        ),
        "dsff_dash_cc_labels": ([_C_U8_P, _C_I32, _C_I32, _C_I32_P, ctypes.POINTER(_C_VOID_P)], _C_I32),
        "dsff_dash_segment_labels": ([_C_U8_P, _C_I32, _C_I32, _C_I32_P, ctypes.POINTER(_C_VOID_P)], _C_I32),
        "dsff_dash_hull": ([_C_U8_P, _C_I32, _C_I32, _C_I32, _C_I32, _C_I32, ctypes.POINTER(_C_VOID_P)], _C_I32),
    }
)


def exposed_zone_map(
    tris: np.ndarray,
    across0: int,
    across1: int,
    axis: int,
    sign: float,
    *,
    is_inner: bool,
    bay_cell: float,
    sample_step: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Exact C++ zone map sampling + accumulation matching `exposed.zone_maps`."""
    lib = load()
    if lib is None:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3):
        return None
    n_tris = int(t_c.shape[0])
    p_codes = _C_VOID_P()
    p_kx = _C_VOID_P()
    p_ky = _C_VOID_P()
    p_d0 = _C_VOID_P()
    cnt = lib.dsff_exposed_zone_map(
        t_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        int(across0),
        int(across1),
        int(axis),
        float(sign),
        1 if is_inner else 0,
        float(bay_cell),
        float(sample_step),
        ctypes.byref(p_codes),
        ctypes.byref(p_kx),
        ctypes.byref(p_ky),
        ctypes.byref(p_d0),
    )
    try:
        if cnt < 0:
            return None
        if cnt == 0:
            return (
                np.empty(0, dtype=np.int64),
                np.empty(0, dtype=np.int64),
                np.empty(0, dtype=np.int64),
                np.empty(0, dtype=np.float64),
            )
        return (
            _take_array(p_codes.value or 0, int(cnt), np.int64),
            _take_array(p_kx.value or 0, int(cnt), np.int64),
            _take_array(p_ky.value or 0, int(cnt), np.int64),
            _take_array(p_d0.value or 0, int(cnt), np.float64),
        )
    finally:
        for p in (p_codes, p_kx, p_ky, p_d0):
            if p.value:
                lib.dsff_accel_free(p.value)


def remap_sub_local(
    flat_i: np.ndarray,
    n_pool: int,
    cur_verts: int,
    max_verts: int,
    *,
    tri_gid: np.ndarray | None = None,
    corner_key: np.ndarray | None = None,
):
    """O(n_flat) single-use first-occurrence remapper without allocating an n_pool array.
    Returns (out_idx, new_i, first_pos, new_gid_or_None), -3 on merge overflow, or None."""
    lib = load()
    if lib is None:
        return None
    fi = (
        flat_i
        if (flat_i.dtype == np.int32 and flat_i.flags.c_contiguous)
        else np.ascontiguousarray(flat_i, dtype=np.int32)
    )
    n_flat = int(fi.size)
    if n_flat == 0:
        e = np.empty(0, dtype=np.int32)
        return e, e, e, (e if tri_gid is not None else None)
    tg_c = (
        None
        if tri_gid is None
        else (
            tri_gid
            if (tri_gid.dtype == np.int32 and tri_gid.flags.c_contiguous)
            else np.ascontiguousarray(tri_gid, dtype=np.int32)
        )
    )
    ck_c = (
        None
        if corner_key is None
        else (
            corner_key
            if (corner_key.dtype == np.int64 and corner_key.flags.c_contiguous)
            else np.ascontiguousarray(corner_key, dtype=np.int64)
        )
    )
    out_idx = np.empty(n_flat, dtype=np.int32)
    out_new_i = np.empty(n_flat, dtype=np.int32)
    out_first = np.empty(n_flat, dtype=np.int32)
    out_gid = np.empty(n_flat, dtype=np.int32) if tg_c is not None else None
    n_new = lib.dsff_remap_sub_local(
        fi.ctypes.data,
        n_flat,
        int(n_pool),
        tg_c.ctypes.data if tg_c is not None else 0,
        ck_c.ctypes.data if ck_c is not None else 0,
        int(cur_verts),
        int(max_verts),
        out_idx.ctypes.data,
        out_new_i.ctypes.data,
        out_first.ctypes.data,
        out_gid.ctypes.data if out_gid is not None else 0,
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    k = int(n_new)
    return out_idx, out_new_i[:k], out_first[:k], (out_gid[:k] if out_gid is not None else None)


def remap_sub_multi(
    gid_remaps: list[np.ndarray],
    n_pool: int,
    flat_i: np.ndarray,
    tri_gid: np.ndarray,
    cur_verts: int,
    max_verts: int,
):
    """Single-pass multi-gid remapper updating per-gid int32 remap arrays in place.
    Returns (out_idx, new_i, first_pos, new_gid), -3 on merge overflow, or None."""
    lib = load()
    if lib is None or not gid_remaps:
        return None
    fi = np.ascontiguousarray(flat_i, dtype=np.int32).ravel()
    tg = np.ascontiguousarray(tri_gid, dtype=np.int32).ravel()
    n_flat = int(fi.size)
    if n_flat == 0:
        e = np.empty(0, dtype=np.int32)
        return e, e, e, e
    n_gids = len(gid_remaps)
    ptrs = (_C_VOID_P * n_gids)(*(r.ctypes.data for r in gid_remaps))
    out_idx = np.empty(n_flat, dtype=np.int32)
    out_new_i = np.empty(n_flat, dtype=np.int32)
    out_first = np.empty(n_flat, dtype=np.int32)
    out_gid = np.empty(n_flat, dtype=np.int32)
    n_new = lib.dsff_remap_sub_multi(
        ptrs,
        n_gids,
        int(n_pool),
        fi.ctypes.data_as(_C_I32_P),
        tg.ctypes.data_as(_C_I32_P),
        n_flat,
        int(cur_verts),
        int(max_verts),
        out_idx.ctypes.data_as(_C_I32_P),
        out_new_i.ctypes.data_as(_C_I32_P),
        out_first.ctypes.data_as(_C_I32_P),
        out_gid.ctypes.data_as(_C_I32_P),
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    k = int(n_new)
    return out_idx, out_new_i[:k], out_first[:k], out_gid[:k]


def encode_sub_vertices(
    stride: int,
    p_pos: np.ndarray,
    p_nrm: np.ndarray,
    p_uv0: np.ndarray,
    p_uv1: np.ndarray,
    p_ao: np.ndarray | None,
    baked_sky: np.ndarray | None,
    new_i: np.ndarray,
    first_pos: np.ndarray | None,
    *,
    wheel_mode: bool = False,
    dy: float = 0.0,
    dz: float = 0.0,
    wheel_fit: tuple = (1.0, 1.0),
    uv0_mode: int = 0,
    uv_xform: tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0),
    const_uv: tuple[float, float] = (0.0, 0.0),
    uv0_corners: np.ndarray | None = None,
    uv1_from_uv0_mode: int = 0,
    uv1_from_uv0_mask: np.ndarray | None = None,
    s9_table_bytes: bytes = b"\x00\x00\x00\x00",
    s9_idx: np.ndarray | None = None,
    angles_f32: np.ndarray | None = None,
    position_scale: float = 4096.0,
    default_ao: float = 1.0,
    forza_ao_full: float = 255.0,
    sky_floor: float = 0.15,
    sky_range: float = 0.85,
) -> bytes | None:
    """Fused transform + UV + AO/sky + VDCL vertex packer for `geometry.py`."""
    lib = load()
    if lib is None:
        return None
    ni = (
        new_i if (new_i.dtype == np.int32 and new_i.flags.c_contiguous) else np.ascontiguousarray(new_i, dtype=np.int32)
    )
    n_new = int(ni.size)
    if n_new == 0:
        return b""
    pos_c = (
        p_pos
        if (p_pos.dtype == np.float64 and p_pos.flags.c_contiguous)
        else np.ascontiguousarray(p_pos, dtype=np.float64)
    )
    nrm_c = (
        p_nrm
        if (p_nrm.dtype == np.float64 and p_nrm.flags.c_contiguous)
        else np.ascontiguousarray(p_nrm, dtype=np.float64)
    )
    uv0_c = (
        p_uv0
        if (p_uv0.dtype == np.float64 and p_uv0.flags.c_contiguous)
        else np.ascontiguousarray(p_uv0, dtype=np.float64)
    )
    uv1_c = (
        p_uv1
        if (p_uv1.dtype == np.float64 and p_uv1.flags.c_contiguous)
        else np.ascontiguousarray(p_uv1, dtype=np.float64)
    )
    n_pool = int(pos_c.shape[0])
    ao_c = (
        None
        if p_ao is None
        else (
            p_ao if (p_ao.dtype == np.uint8 and p_ao.flags.c_contiguous) else np.ascontiguousarray(p_ao, dtype=np.uint8)
        )
    )
    sky_c = (
        None
        if baked_sky is None
        else (
            baked_sky
            if (baked_sky.dtype == np.float64 and baked_sky.flags.c_contiguous)
            else np.ascontiguousarray(baked_sky, dtype=np.float64)
        )
    )
    fp_c = (
        None
        if first_pos is None
        else (
            first_pos
            if (first_pos.dtype == np.int32 and first_pos.flags.c_contiguous)
            else np.ascontiguousarray(first_pos, dtype=np.int32)
        )
    )
    uvc_c = (
        None
        if uv0_corners is None
        else (
            uv0_corners
            if (uv0_corners.dtype == np.float64 and uv0_corners.flags.c_contiguous)
            else np.ascontiguousarray(uv0_corners, dtype=np.float64)
        )
    )
    m_c = (
        None
        if uv1_from_uv0_mask is None
        else (
            uv1_from_uv0_mask
            if (uv1_from_uv0_mask.dtype == np.uint8 and uv1_from_uv0_mask.flags.c_contiguous)
            else np.ascontiguousarray(uv1_from_uv0_mask, dtype=np.uint8)
        )
    )
    s9_t = np.frombuffer(s9_table_bytes, dtype=np.uint8)
    n_s9 = len(s9_table_bytes) // 4
    s9i_c = (
        None
        if s9_idx is None
        else (
            s9_idx
            if (s9_idx.dtype == np.int32 and s9_idx.flags.c_contiguous)
            else np.ascontiguousarray(s9_idx, dtype=np.int32)
        )
    )
    ang_c = (
        None
        if angles_f32 is None
        else (
            angles_f32
            if (angles_f32.dtype == np.float32 and angles_f32.flags.c_contiguous)
            else np.ascontiguousarray(angles_f32, dtype=np.float32)
        )
    )
    w_sx, w_sr = float(wheel_fit[0]), float(wheel_fit[1])
    w_cx, w_cy, w_cz = (
        (float(wheel_fit[2]), float(wheel_fit[3]), float(wheel_fit[4])) if len(wheel_fit) >= 5 else (0.0, 0.0, 0.0)
    )
    out = np.empty(n_new * stride, dtype=np.uint8)
    rc = lib.dsff_encode_sub_vertices(
        int(stride),
        pos_c.ctypes.data,
        nrm_c.ctypes.data,
        uv0_c.ctypes.data,
        uv1_c.ctypes.data,
        ao_c.ctypes.data if ao_c is not None else 0,
        sky_c.ctypes.data if sky_c is not None else 0,
        n_pool,
        ni.ctypes.data,
        fp_c.ctypes.data if fp_c is not None else 0,
        n_new,
        1 if wheel_mode else 0,
        float(dy),
        float(dz),
        w_cx,
        w_cy,
        w_cz,
        w_sx,
        w_sr,
        int(uv0_mode),
        float(uv_xform[0]),
        float(uv_xform[1]),
        float(uv_xform[2]),
        float(uv_xform[3]),
        float(const_uv[0]),
        float(const_uv[1]),
        uvc_c.ctypes.data if uvc_c is not None else 0,
        int(uvc_c.size // 2) if uvc_c is not None else 0,
        int(uv1_from_uv0_mode),
        m_c.ctypes.data if m_c is not None else 0,
        s9_t.ctypes.data,
        s9i_c.ctypes.data if s9i_c is not None else 0,
        int(n_s9),
        ang_c.ctypes.data if ang_c is not None else 0,
        float(position_scale),
        float(default_ao),
        float(forza_ao_full),
        float(sky_floor),
        float(sky_range),
        out.ctypes.data,
    )
    if rc != 0:
        return None
    return out.tobytes()


def tyre_uvs(
    tris_pos: np.ndarray,
    r_in: float,
    r_out: float,
    x_min: float,
    x_max: float,
    tread_edges,
    side_edges,
    tread_uv: tuple[float, float, float, float],
    ring_uv: tuple[float, float, float, float],
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ TyreMap.uvs + round(..., 5); returns (uv (N*3, 2) f64, qkey (N*3,) i64) or None."""
    lib = load()
    if lib is None:
        return None
    tp = np.ascontiguousarray(tris_pos, dtype=np.float64)
    if tp.ndim != 3 or tp.shape[1:] != (3, 3):
        return None
    n_tris = int(tp.shape[0])
    if n_tris == 0:
        return np.empty((0, 2), dtype=np.float64), np.empty(0, dtype=np.int64)
    te = np.ascontiguousarray(tread_edges, dtype=np.float64).ravel()
    se = np.ascontiguousarray(side_edges, dtype=np.float64).ravel()
    tuv = np.ascontiguousarray(tread_uv, dtype=np.float64).ravel()
    ruv = np.ascontiguousarray(ring_uv, dtype=np.float64).ravel()
    uv_out = np.empty((n_tris * 3, 2), dtype=np.float64)
    qk_out = np.empty(n_tris * 3, dtype=np.int64)
    rc = lib.dsff_tyre_uvs(
        tp.ctypes.data_as(_C_DBL_P),
        n_tris,
        float(r_in),
        float(r_out),
        float(x_min),
        float(x_max),
        te.ctypes.data_as(_C_DBL_P),
        int(te.size),
        se.ctypes.data_as(_C_DBL_P),
        int(se.size),
        tuv.ctypes.data_as(_C_DBL_P),
        ruv.ctypes.data_as(_C_DBL_P),
        uv_out.ctypes.data_as(_C_DBL_P),
        qk_out.ctypes.data_as(_C_I64_P),
    )
    if rc != 0:
        return None
    return uv_out, qk_out


def uv1_lookup_direct(
    centroids: np.ndarray,
    grid_values: np.ndarray,
    accel_data: tuple,
    q_pts: np.ndarray,
    has_pts: np.ndarray,
    nrm_pts: np.ndarray,
    k: int,
    slack: float,
    facing_weight: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Direct C++ UV1 lookup for small grids (<= 128 tris) without GridHandle creation."""
    lib = load()
    if lib is None or len(grid_values) == 0 or len(grid_values) > 128:
        return None
    corners_p, edges_p, normals_p, tuvs_p = accel_data
    c_c = (
        centroids
        if (centroids.dtype == np.float64 and centroids.flags.c_contiguous)
        else np.ascontiguousarray(centroids, dtype=np.float64)
    )
    gv_c = (
        grid_values
        if (grid_values.dtype == np.int64 and grid_values.flags.c_contiguous)
        else np.ascontiguousarray(grid_values, dtype=np.int64)
    )
    q_c = (
        q_pts
        if (q_pts.dtype == np.float64 and q_pts.flags.c_contiguous)
        else np.ascontiguousarray(q_pts, dtype=np.float64)
    )
    h_c = (
        has_pts.view(np.uint8)
        if (has_pts.dtype == np.bool_ and has_pts.flags.c_contiguous)
        else np.ascontiguousarray(has_pts, dtype=np.uint8)
    )
    n_c = (
        nrm_pts
        if (nrm_pts.dtype == np.float64 and nrm_pts.flags.c_contiguous)
        else np.ascontiguousarray(nrm_pts, dtype=np.float64)
    )
    n_q = int(q_c.shape[0])
    out_u = np.empty(n_q, dtype=np.float64)
    out_v = np.empty(n_q, dtype=np.float64)
    out_tri = np.empty(n_q, dtype=np.int64)
    out_bad = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_uv1_lookup_direct(
        c_c.ctypes.data,
        gv_c.ctypes.data,
        int(gv_c.size),
        corners_p.ctypes.data,
        edges_p.ctypes.data,
        normals_p.ctypes.data,
        tuvs_p.ctypes.data,
        int(corners_p.shape[0]),
        q_c.ctypes.data,
        h_c.ctypes.data,
        n_c.ctypes.data,
        n_q,
        int(k),
        float(slack),
        float(facing_weight),
        out_u.ctypes.data,
        out_v.ctypes.data,
        out_tri.ctypes.data,
        out_bad.ctypes.data,
    )
    if rc != 0:
        return None
    return out_u, out_v, out_tri, out_bad.view(np.bool_)


def damage_disp_handle(
    grid_handle,
    grid_values: np.ndarray,
    f_disp: np.ndarray,
    queries: np.ndarray,
    k: int,
    slack: float,
    scale: tuple[float, float, float],
    *,
    flip_x: bool,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Fused GridHandle BVH k-nearest + weighted crush displacement."""
    lib = load()
    if lib is None or grid_handle is None or grid_handle.closed:
        return None
    gv_c = (
        grid_values
        if (grid_values.dtype == np.int64 and grid_values.flags.c_contiguous)
        else np.ascontiguousarray(grid_values, dtype=np.int64)
    )
    fd_c = (
        f_disp
        if (f_disp.dtype == np.float64 and f_disp.flags.c_contiguous)
        else np.ascontiguousarray(f_disp, dtype=np.float64)
    )
    q_c = (
        queries
        if (queries.dtype == np.float64 and queries.flags.c_contiguous)
        else np.ascontiguousarray(queries, dtype=np.float64)
    )
    n_q = int(q_c.shape[0])
    out_disp = np.empty((n_q, 3), dtype=np.float64)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_damage_disp_handle(
        grid_handle._handle,
        gv_c.ctypes.data,
        fd_c.ctypes.data,
        int(fd_c.shape[0]),
        q_c.ctypes.data,
        n_q,
        int(k),
        float(slack),
        float(scale[0]),
        float(scale[1]),
        float(scale[2]),
        1 if flip_x else 0,
        out_disp.ctypes.data,
        out_slow.ctypes.data,
    )
    if rc != 0:
        return None
    return out_disp, out_slow.view(np.bool_)


class PinGridHandle:
    """RAII wrapper for a native dsff_pin_grid_create handle."""

    __slots__ = ("_lib", "_ptr")

    def __init__(self, lib: ctypes.CDLL, ptr: int):
        self._lib = lib
        self._ptr = ptr

    @property
    def closed(self) -> bool:
        return not self._ptr

    def close(self) -> None:
        if self._ptr:
            ptr = self._ptr
            self._ptr = 0
            with contextlib.suppress(OSError, AttributeError):
                self._lib.dsff_pin_grid_destroy(ptr)

    def __del__(self) -> None:
        self.close()


def pin_grid_create(pts: np.ndarray, seam_reach: float) -> PinGridHandle | None:
    lib = load()
    if lib is None or len(pts) == 0:
        return None
    p_c = pts if (pts.dtype == np.float64 and pts.flags.c_contiguous) else np.ascontiguousarray(pts, dtype=np.float64)
    ptr = lib.dsff_pin_grid_create(p_c.ctypes.data, int(p_c.shape[0]), float(seam_reach))
    return PinGridHandle(lib, ptr) if ptr else None


def pin_grid_query(handle: PinGridHandle, queries: np.ndarray) -> tuple[np.ndarray, bool] | None:
    """Query persistent PinGridHandle; returns (weights (N,) f64, any_less_than_1) or None."""
    lib = load()
    if lib is None or handle is None or handle.closed:
        return None
    q_c = (
        queries
        if (queries.dtype == np.float64 and queries.flags.c_contiguous)
        else np.ascontiguousarray(queries, dtype=np.float64)
    )
    n_q = int(q_c.shape[0])
    out = np.empty(n_q, dtype=np.float64)
    rc = lib.dsff_pin_grid_query(handle._ptr, q_c.ctypes.data, n_q, out.ctypes.data)
    if rc < 0:
        return None
    return out, (rc != 0)


def seam_group_packed(codes: np.ndarray, pair_masks: np.ndarray, near: float) -> np.ndarray | None:
    """Exact C++ replacement for `damage/plan.py:_group_seam_cells_packed`."""
    lib = load()
    if lib is None:
        return None
    c_c = (
        codes if (codes.dtype == np.int64 and codes.flags.c_contiguous) else np.ascontiguousarray(codes, dtype=np.int64)
    )
    m_c = (
        pair_masks
        if (pair_masks.dtype == np.int64 and pair_masks.flags.c_contiguous)
        else np.ascontiguousarray(pair_masks, dtype=np.int64)
    )
    n = int(c_c.size)
    out = np.empty(n, dtype=np.int32)
    rc = lib.dsff_seam_group_packed(c_c.ctypes.data, m_c.ctypes.data, n, float(near), out.ctypes.data)
    return out if rc == 0 else None


def damage_expose(
    buf: bytearray,
    stride: int,
    o5: int,
    v_arr: np.ndarray,
    sentinel_u32: np.ndarray,
    tag_rect: np.ndarray,
    tag_au: np.ndarray,
    tag_av: np.ndarray,
    tag_kind: np.ndarray,
    zone_sky: np.ndarray,
    inner_sky: float,
    box_valid: np.ndarray,
    box_lo: np.ndarray,
    box_hi: np.ndarray,
    inner_box_choice: int,
    position_units: float,
) -> np.ndarray | None:
    """Exact C++ in-place replacement for `damage/plan.py:DamagePlan._expose`."""
    lib = load()
    if lib is None:
        return None
    v_c = (
        v_arr if (v_arr.dtype == np.int64 and v_arr.flags.c_contiguous) else np.ascontiguousarray(v_arr, dtype=np.int64)
    )
    buf_u8 = np.frombuffer(buf, dtype=np.uint8)
    counts = np.zeros(5, dtype=np.int64)
    rc = lib.dsff_damage_expose(
        buf_u8.ctypes.data,
        int(buf_u8.size),
        int(stride),
        int(o5),
        v_c.ctypes.data,
        int(v_c.size),
        sentinel_u32.ctypes.data,
        tag_rect.ctypes.data,
        tag_au.ctypes.data,
        tag_av.ctypes.data,
        tag_kind.ctypes.data,
        int(sentinel_u32.size),
        zone_sky.ctypes.data,
        float(inner_sky),
        box_valid.ctypes.data,
        box_lo.ctypes.data,
        box_hi.ctypes.data,
        int(inner_box_choice),
        float(position_units),
        counts.ctypes.data,
    )
    del buf_u8
    return counts if rc == 0 else None


def part_components(tri_vids: np.ndarray, n_verts: int) -> np.ndarray | None:
    """Exact C++ replacement for `damage/parts.py:part_components_arrays`."""
    lib = load()
    if lib is None:
        return None
    tv = (
        tri_vids
        if (tri_vids.dtype == np.int32 and tri_vids.flags.c_contiguous)
        else np.ascontiguousarray(tri_vids, dtype=np.int32)
    )
    n_tris = int(tv.shape[0])
    out = np.empty(n_tris, dtype=np.int32)
    rc = lib.dsff_part_components(tv.ctypes.data, n_tris, int(n_verts), out.ctypes.data)
    return out if rc >= 0 else None


def grid_create_bvh(pts: np.ndarray, cell: float) -> GridHandle | None:
    """Create a fast BVH-only GridHandle for n_pts > 64 without building Python cell-grid arrays."""
    lib = load()
    if lib is None or len(pts) <= 64:
        return None
    pts_c = pts if (pts.dtype == np.float64 and pts.flags.c_contiguous) else np.ascontiguousarray(pts, dtype=np.float64)
    if pts_c.ndim != 2 or pts_c.shape[1] != 3:
        return None
    null_i64 = ctypes.cast(0, _C_I64_P)
    h = lib.dsff_grid_create(
        pts_c.ctypes.data_as(_C_DBL_P),
        int(pts_c.shape[0]),
        float(cell),
        0,
        0,
        0,
        0,
        0,
        0,
        null_i64,
        null_i64,
        null_i64,
        null_i64,
        0,
        null_i64,
    )
    return GridHandle(lib, int(h), int(pts_c.shape[0])) if h else None


def ima_encode_many(x: np.ndarray, lengths: list[int] | np.ndarray, *, lookahead: bool = False) -> np.ndarray | None:
    """Exact fused C++17+SSE2 replacement for `wwise_bank.encode_ima_many`."""
    lib = load()
    if lib is None:
        return None
    x_c = np.ascontiguousarray(x, dtype=np.int32)
    if x_c.ndim != 2 or x_c.shape[1] != 64:
        return None
    len_c = np.ascontiguousarray(lengths, dtype=np.int64)
    if len_c.ndim != 1:
        return None
    n_blocks = int(x_c.shape[0])
    out = np.empty((n_blocks, 36), dtype=np.uint8)
    rc = lib.dsff_ima_encode_many(
        x_c.ctypes.data_as(_C_I32_P) if n_blocks else ctypes.cast(0, _C_I32_P),
        n_blocks,
        len_c.ctypes.data_as(_C_I64_P) if len_c.size else ctypes.cast(0, _C_I64_P),
        int(len_c.size),
        1 if lookahead else 0,
        out.ctypes.data_as(_C_U8_P) if n_blocks else ctypes.cast(0, _C_U8_P),
    )
    if rc != 0:
        return None
    return out


def dash_triangles_blend(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    *,
    empty: bool,
    pos_pts: np.ndarray | None,
    pos_uv: np.ndarray | None,
    neg_pts: np.ndarray | None,
    neg_uv: np.ndarray | None,
    mask_u8: np.ndarray | None,
    rgb,
    a_total: float,
) -> bool:
    """Exact fused C++17+SSE2 replacement for `dash_scene.Canvas.triangles` + `blend`."""
    lib = load()
    if lib is None:
        return False
    if dst_rgb.dtype != np.float32 or dst_rgb.ndim != 3 or dst_rgb.shape[2] != 3:
        return False
    if dst_rgb.strides[2] != 4 or dst_rgb.strides[1] != 12 or dst_rgb.strides[0] % 12 != 0:
        return False
    h, w = int(dst_rgb.shape[0]), int(dst_rgb.shape[1])
    dst_stride_px = int(dst_rgb.strides[0] // 12)
    if dst_alpha is not None and (
        dst_alpha.dtype != np.float32
        or dst_alpha.shape != (h, w)
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_stride_px * 4
    ):
        return False
    null_d = ctypes.cast(0, _C_DBL_P)
    null_u8 = ctypes.cast(0, _C_U8_P)
    pp = np.ascontiguousarray(pos_pts, dtype=np.float64) if pos_pts is not None and len(pos_pts) else None
    pu = np.ascontiguousarray(pos_uv, dtype=np.float64) if pos_uv is not None and len(pos_uv) else None
    np_ = np.ascontiguousarray(neg_pts, dtype=np.float64) if neg_pts is not None and len(neg_pts) else None
    nu = np.ascontiguousarray(neg_uv, dtype=np.float64) if neg_uv is not None and len(neg_uv) else None
    mu = np.ascontiguousarray(mask_u8, dtype=np.uint8) if mask_u8 is not None else None
    rc = lib.dsff_dash_triangles_blend(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P),
        dst_stride_px,
        h,
        w,
        1 if empty else 0,
        pp.ctypes.data_as(_C_DBL_P) if pp is not None else null_d,
        pu.ctypes.data_as(_C_DBL_P) if pu is not None else null_d,
        int(pp.shape[0]) if pp is not None else 0,
        np_.ctypes.data_as(_C_DBL_P) if np_ is not None else null_d,
        nu.ctypes.data_as(_C_DBL_P) if nu is not None else null_d,
        int(np_.shape[0]) if np_ is not None else 0,
        mu.ctypes.data_as(_C_U8_P) if mu is not None else null_u8,
        float(np.float32(rgb[0])),
        float(np.float32(rgb[1])),
        float(np.float32(rgb[2])),
        float(np.float32(a_total)),
    )
    return rc == 0


def dash_quad_blend_direct(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    buf_x0: int,
    buf_y0: int,
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    mat: np.ndarray,
    t: np.ndarray,
    ox: float,
    oy: float,
    scale: float,
    colour,
    op: float,
    tex,
    *,
    square_alpha: bool = False,
    empty: bool = False,
    pres_w: float = 1280.0,
    pres_h: float = 720.0,
    alpha_box: tuple[int, int, int, int] | None = None,
) -> tuple[int, int] | None:
    """Exact fused C++17+SSE2 direct quad rasterizer + source-over blend into Canvas buffers."""
    lib = load()
    if lib is None:
        return None
    if dst_rgb.dtype != np.float32 or dst_rgb.ndim != 3 or dst_rgb.shape[2] != 3:
        return None
    if dst_rgb.strides[2] != 4 or dst_rgb.strides[1] != 12 or dst_rgb.strides[0] % 12 != 0:
        return None
    dst_stride_px = int(dst_rgb.strides[0] // 12)
    if dst_alpha is not None and (
        dst_alpha.dtype != np.float32
        or dst_alpha.shape != dst_rgb.shape[:2]
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_stride_px * 4
    ):
        return None
    if x0 < buf_x0 or y0 < buf_y0 or x1 > buf_x0 + dst_rgb.shape[1] or y1 > buf_y0 + dst_rgb.shape[0]:
        return None
    has_xform = 0
    pu = pv = 0.0
    su = sv = 1.0
    img = None
    if tex is not None:
        if isinstance(tex, tuple):
            _, img, (pu, pv, su, sv) = tex
            has_xform = 1
        else:
            img = tex
        if img.ndim != 3 or img.shape[2] != 4:
            return None
        img = img if (img.dtype == np.float32 and img.flags.c_contiguous) else np.ascontiguousarray(img, np.float32)
    c0 = float(np.float32(colour[0]))
    c1 = float(np.float32(colour[1]))
    c2 = float(np.float32(colour[2]))
    op_a = float(np.float32(np.float32(colour[3]) * op))
    hy0 = _C_I32(0)
    hy1 = _C_I32(0)
    if img is not None:
        ih, iw = int(img.shape[0]), int(img.shape[1])
        tx0, tx1, ty0, ty1 = alpha_box if alpha_box is not None else (0, iw, 0, ih)
    else:
        ih = iw = tx0 = tx1 = ty0 = ty1 = 0
    rc = lib.dsff_dash_quad_blend_direct(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P),
        dst_stride_px,
        int(buf_x0),
        int(buf_y0),
        int(x0),
        int(x1),
        int(y0),
        int(y1),
        float(mat[0, 0]),
        float(mat[0, 1]),
        float(mat[1, 0]),
        float(mat[1, 1]),
        float(t[0]),
        float(t[1]),
        float(ox),
        float(oy),
        float(scale),
        float(pres_w),
        float(pres_h),
        c0,
        c1,
        c2,
        op_a,
        1 if square_alpha else 0,
        1 if empty else 0,
        img.ctypes.data_as(_C_FLT_P) if img is not None else ctypes.cast(0, _C_FLT_P),
        ih,
        iw,
        int(tx0),
        int(tx1),
        int(ty0),
        int(ty1),
        has_xform,
        float(pu),
        float(pv),
        float(su),
        float(sv),
        ctypes.byref(hy0),
        ctypes.byref(hy1),
    )
    if rc != 0:
        return None
    return int(hy0.value), int(hy1.value)


def dash_blur_roi(
    a: np.ndarray,
    weight: np.ndarray,
    k: np.ndarray,
    iy0: int,
    iy1: int,
    ix0: int,
    ix1: int,
    oy0: int,
    oy1: int,
    ox0: int,
    ox1: int,
    top_pad: int,
    bot_pad: int,
    left_pad: int,
    right_pad: int,
    *,
    mul_w_out: bool = False,
) -> np.ndarray | None:
    """Exact C++ ROI Gaussian blur without Python p0 allocation, optional output weight multiply."""
    lib = load()
    if lib is None or a.ndim != 3 or weight.ndim != 2:
        return None
    c = int(a.shape[2])
    a_c = a if (a.dtype == np.float32 and a.flags.c_contiguous) else np.ascontiguousarray(a, np.float32)
    w_c = (
        weight
        if (weight.dtype == np.float32 and weight.flags.c_contiguous)
        else np.ascontiguousarray(weight, np.float32)
    )
    k_c = k if (k.dtype == np.float32 and k.flags.c_contiguous) else np.ascontiguousarray(k, np.float32)
    oh, ow = oy1 - oy0, ox1 - ox0
    out = np.empty((oh, ow, c), dtype=np.float32)
    rc = lib.dsff_dash_blur_roi(
        a_c.ctypes.data_as(_C_FLT_P),
        int(a_c.shape[1]) * c,
        w_c.ctypes.data_as(_C_FLT_P),
        int(w_c.shape[1]),
        c,
        k_c.ctypes.data_as(_C_FLT_P),
        int(k_c.size),
        int(iy0),
        int(iy1),
        int(ix0),
        int(ix1),
        int(oy0),
        int(oy1),
        int(ox0),
        int(ox1),
        int(top_pad),
        int(bot_pad),
        int(left_pad),
        int(right_pad),
        1 if mul_w_out else 0,
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def dash_cc_labels(mask: np.ndarray, *, need_labels: bool = True):
    """Exact C++ 8-connected components matching `digital_dash._labels` and `_components`."""
    lib = load()
    if lib is None or mask.ndim != 2:
        return None
    h, w = int(mask.shape[0]), int(mask.shape[1])
    m_c = (
        mask.view(np.uint8)
        if (mask.dtype == np.bool_ and mask.flags.c_contiguous)
        else np.ascontiguousarray(mask, np.uint8)
    )
    labels = np.empty((h, w), dtype=np.int32) if need_labels else None
    boxes_p = _C_VOID_P()
    n_labs = lib.dsff_dash_cc_labels(
        m_c.ctypes.data_as(_C_U8_P) if m_c.size else ctypes.cast(0, _C_U8_P),
        h,
        w,
        labels.ctypes.data_as(_C_I32_P) if (labels is not None and labels.size) else ctypes.cast(0, _C_I32_P),
        ctypes.byref(boxes_p),
    )
    try:
        if n_labs < 0:
            return None
        if n_labs == 0:
            boxes = []
        else:
            arr = _take_array(boxes_p.value or 0, int(n_labs) * 4, np.int32).reshape(int(n_labs), 4)
            boxes = [tuple(r) for r in arr.tolist()]
        return (labels, boxes) if need_labels else boxes
    finally:
        if boxes_p.value:
            lib.dsff_accel_free(boxes_p.value)


def dash_segment_labels(mask: np.ndarray):
    """Exact C++ replacement for `digital_dash._segment_labels`."""
    lib = load()
    if lib is None or mask.ndim != 2:
        return None
    h, w = int(mask.shape[0]), int(mask.shape[1])
    m_c = (
        mask.view(np.uint8)
        if (mask.dtype == np.bool_ and mask.flags.c_contiguous)
        else np.ascontiguousarray(mask, np.uint8)
    )
    labels = np.empty((h, w), dtype=np.int32)
    boxes_p = _C_VOID_P()
    n_labs = lib.dsff_dash_segment_labels(
        m_c.ctypes.data_as(_C_U8_P) if m_c.size else ctypes.cast(0, _C_U8_P),
        h,
        w,
        labels.ctypes.data_as(_C_I32_P) if labels.size else ctypes.cast(0, _C_I32_P),
        ctypes.byref(boxes_p),
    )
    try:
        if n_labs < 0:
            return None
        if n_labs == 0:
            boxes = []
        else:
            arr = _take_array(boxes_p.value or 0, int(n_labs) * 4, np.int32).reshape(int(n_labs), 4)
            boxes = [tuple(r) for r in arr.tolist()]
        return labels, boxes
    finally:
        if boxes_p.value:
            lib.dsff_accel_free(boxes_p.value)


def dash_hull(group: np.ndarray, x0: int, y0: int, *, corners: bool = True) -> list | None:
    """Exact C++ Andrew's monotone chain matching `digital_dash._hull`."""
    lib = load()
    if lib is None or group.ndim != 2:
        return None
    gh, gw = int(group.shape[0]), int(group.shape[1])
    g_c = (
        group.view(np.uint8)
        if (group.dtype == np.bool_ and group.flags.c_contiguous)
        else np.ascontiguousarray(group, np.uint8)
    )
    pts_p = _C_VOID_P()
    n_pts = lib.dsff_dash_hull(
        g_c.ctypes.data_as(_C_U8_P) if g_c.size else ctypes.cast(0, _C_U8_P),
        gh,
        gw,
        int(x0),
        int(y0),
        1 if corners else 0,
        ctypes.byref(pts_p),
    )
    try:
        if n_pts < 0:
            return None
        if n_pts == 0:
            return []
        arr = _take_array(pts_p.value or 0, int(n_pts) * 2, np.float64).reshape(int(n_pts), 2)
        if corners:
            return [(int(x), int(y)) for x, y in arr.tolist()]
        return [(x, y) for x, y in arr.tolist()]
    finally:
        if pts_p.value:
            lib.dsff_accel_free(pts_p.value)


def dash_write_image_ss2_lut(
    src_rgb: np.ndarray,
    dst: np.ndarray,
    *,
    src_alpha: np.ndarray | None = None,
    lut: np.ndarray | None = None,
) -> bool:
    """Fused ss=2 2x2 box-filter + optional alpha unpremultiply + exact LUT/linear uint8 write."""
    lib = load()
    if lib is None:
        return False
    if src_rgb.dtype != np.float32 or src_rgb.ndim != 3 or src_rgb.shape[2] != 3:
        return False
    if src_rgb.strides[2] != 4 or src_rgb.strides[1] != 12 or src_rgb.strides[0] % 12 != 0:
        return False
    dst_ch = 4 if src_alpha is not None else 3
    if dst.dtype != np.uint8 or dst.ndim != 3 or dst.shape[2] != dst_ch:
        return False
    if dst.strides[2] != 1 or dst.strides[1] != dst_ch or dst.strides[0] % dst_ch != 0:
        return False
    out_h, out_w = int(dst.shape[0]), int(dst.shape[1])
    if src_rgb.shape[0] < out_h * 2 or src_rgb.shape[1] < out_w * 2:
        return False
    a_ptr = ctypes.cast(0, _C_FLT_P)
    a_stride = 0
    if src_alpha is not None:
        if (
            src_alpha.dtype != np.float32
            or src_alpha.ndim != 2
            or src_alpha.shape[0] < out_h * 2
            or src_alpha.shape[1] < out_w * 2
            or src_alpha.strides[1] != 4
            or src_alpha.strides[0] % 4 != 0
        ):
            return False
        a_ptr = src_alpha.ctypes.data_as(_C_FLT_P)
        a_stride = int(src_alpha.strides[0] // 4)
    lut_c = None
    if lut is not None:
        lut_c = lut if (lut.dtype == np.uint8 and lut.flags.c_contiguous) else np.ascontiguousarray(lut, np.uint8)
    rc = lib.dsff_dash_write_image_ss2_lut(
        src_rgb.ctypes.data_as(_C_FLT_P),
        int(src_rgb.strides[0] // 12),
        a_ptr,
        a_stride,
        dst.ctypes.data_as(_C_U8_P),
        int(dst.strides[0] // dst_ch),
        dst_ch,
        out_h,
        out_w,
        lut_c.ctypes.data_as(_C_U8_P) if lut_c is not None else ctypes.cast(0, _C_U8_P),
        int(lut_c.size) if lut_c is not None else 0,
    )
    return rc == 0


def wheel_paint_scale_apply(rgba: np.ndarray, label: np.ndarray, luts: np.ndarray) -> bool:
    """In-place wheel PaintScale LUT application matching dsf_materials._wheel_paint_scale."""
    lib = load()
    if lib is None:
        return False
    if rgba.dtype != np.uint8 or rgba.ndim != 3 or rgba.shape[2] != 4 or not rgba.flags.c_contiguous:
        return False
    h, w = int(rgba.shape[0]), int(rgba.shape[1])
    if label.dtype != np.int16 or label.shape != (h, w) or not label.flags.c_contiguous:
        return False
    if luts.dtype != np.uint8 or luts.ndim != 2 or luts.shape[1] != 256 or not luts.flags.c_contiguous:
        return False
    rc = lib.dsff_wheel_paint_scale_apply(
        rgba.ctypes.data_as(_C_U8_P),
        h,
        w,
        label.ctypes.data_as(_C_I16_P),
        luts.ctypes.data_as(_C_U8_P),
        int(luts.shape[0]),
    )
    return rc == 0
