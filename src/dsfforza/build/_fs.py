"""Small filesystem helpers shared across the build and game tools (no heavy imports)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any


def write_atomic(path: Path | str, data: bytes | str, *, keep_if_locked: bool = False) -> None:
    """Write a file under a temporary name, then rename it into place, so a reader in
    another process never sees half of it. With `keep_if_locked=True` (for idempotent
    caches shared across parallel workers), a `PermissionError` from replacing an open
    target keeps the existing copy."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    temp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        temp.write_bytes(raw)
        try:
            temp.replace(target)
        except PermissionError:
            if not (keep_if_locked and target.exists()):
                raise
    finally:
        temp.unlink(missing_ok=True)


def read_json(path: Path | str, default: Any = None) -> Any:
    """Parse JSON from `path` (UTF-8, with or without BOM); `default` if missing or invalid."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def sha256_file(path: Path | str) -> str:
    """Lower-case hex SHA-256 of a file, streamed."""
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def link_or_copy(src: Path | str, dst: Path | str, *, min_size: int = 0) -> None:
    """Hard-link `src` to `dst` (when at least `min_size` bytes), else copy it."""
    src, dst = Path(src), Path(dst)  # shutil.copytree passes strings
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.unlink(missing_ok=True)
    if min_size <= 0 or src.stat().st_size >= min_size:
        with contextlib.suppress(OSError):
            os.link(src, dst)
            return
    shutil.copy2(src, dst)
