#!/usr/bin/env python3
"""Headless Linux Wine + DXVK + Mesa lavapipe test runner for Driver: San Francisco.

Runs inside the dsfforza-wine Docker container with /run_work mounted.
Stages /run_work/game and the Wine profile from /run_work/job.json, launches
Xvfb + wine Driver.exe (using dsfcars.asi's built-in Lua bootstrapper, with no
DriverNGHook), drives the Story load and probe observe loop, captures captioned
screenshots, and writes result.json, events.json, and collected logs into
/run_work/out/.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

CAPTION_PX = 22
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
)

X11_KEYSYMS: dict[str, str] = {
    "Up": "Up",
    "Down": "Down",
    "Left": "Left",
    "Right": "Right",
    "Space": "space",
    "Shift": "Shift_L",
    "W": "w",
    "A": "a",
    "S": "s",
    "D": "d",
    "Enter": "Return",
    "Esc": "Escape",
    "Tab": "Tab",
    "Q": "q",
    "E": "e",
}

LIGHT_DRIVE_STEPS: tuple[tuple[str, float, tuple[tuple[float, str], ...]], ...] = (
    ("None", 2.5, ((2.0, "0idle"),)),
    ("Up", 2.2, ((1.6, "6throttle"),)),
    ("Down", 3.0, ((0.25, "1brake"), (0.7, "2brake"), (2.7, "3reverse"))),
    ("Up", 0.7, ((0.35, "4brakeup"),)),
    ("None", 2.5, ((2.2, "5idle"),)),
)

_PORTED_LUA_RE = re.compile(r'\[(\d+)\]\s*=\s*\{\s*host\s*=\s*(\d+),\s*media\s*=\s*"([^"]*)",\s*name\s*=\s*"([^"]*)"')
_SHOT_LINE_RE = re.compile(r"\[dsfforza\] shot (\d+): ([^\r\n]*)")
_PROBE_ID_RE = re.compile(r"\[dsfforza\] id (\d+): ")
_UNPAUSE_GO_RE = re.compile(
    r"\[dsfforza\] (harness go after|no go from the harness|id \d+: spawn returned|id \d+: PLAYER IS DRIVING|done|error)"
)
_DONE_OR_ERROR_RE = re.compile(r"\[dsfforza\] (done|error)")
_LIGHTS_READY_RE = re.compile(r"\[dsfforza\.lights\] id (\d+): ready (\d+) phases")
_DYNO_READY_RE = re.compile(r"\[dsfforza\] dyno (\d+) r(\d+) ready")
_DYNO_TRACE_RE = re.compile(r"\[dsfforza\] dy (\d+) 1 (\d+) ([\d.]+)")
_TRAFFIC_ENABLED_RE = re.compile(r"TrafficDiag:.*enabled=1")


class RunFailureError(RuntimeError):
    """Expected run-time failure recorded into result.json."""


# ---------------------------------------------------------------------------
# Pure helpers (file staging, INI rewriting, config.lua, parsing, captions)
# ---------------------------------------------------------------------------


def parse_int_list(value: Any) -> list[int]:
    if not value:
        return []
    if isinstance(value, list):
        return [int(v) for v in value]
    return [int(part.strip()) for part in str(value).split(",") if part.strip()]


def parse_str_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def parse_resolution(text: str) -> tuple[int, int]:
    parts = text.lower().split("x", 1)
    if len(parts) != 2:
        raise ValueError(f"invalid resolution {text!r}; expected WxH")
    w, h = int(parts[0].strip()), int(parts[1].strip())
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid resolution {text!r}; width and height must be positive")
    return w, h


def file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def is_chnk_v4(path: Path) -> bool:
    """Return True if path starts with a CHNK v4 header (magic 'CHNK', version 4 at +12)."""
    with path.open("rb") as fh:
        header = fh.read(16)
    return len(header) == 16 and header[:4] == b"CHNK" and struct.unpack_from("<I", header, 12)[0] == 4


def resolve_case_path(root: Path, rel_path: str) -> Path:
    """Resolve a Windows/POSIX relative path under root, matching existing entries case-insensitively."""
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p and p != "."]
    current = root
    for part in parts:
        matched: Path | None = None
        if current.is_dir():
            lower = part.lower()
            for child in current.iterdir():
                if child.name.lower() == lower:
                    matched = child
                    break
        current = matched if matched is not None else current / part
    return current


def unlink_if_exists(path: Path) -> None:
    """Remove an existing file or symlink (never mutating a hardlink target)."""
    if path.is_symlink() or path.exists():
        path.unlink()


def write_text_unlinked(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    unlink_if_exists(path)
    path.write_text(text, encoding=encoding)


def copy_file_unlinked(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    unlink_if_exists(dst)
    shutil.copy2(src, dst)


def link_or_copy_unlinked(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    unlink_if_exists(dst)
    try:
        dst.symlink_to(src.resolve())
    except OSError:
        shutil.copy2(src, dst)


def rewrite_enhanced_ini(text: str, *, guest: bool = True) -> str:
    """Mirror Get-RunEnhancedIni -Guest from tools/wsb/guest/guest-game.ps1."""
    off = {"DLSS5": {"Export", "Helper"}, "DLAA": {"Enable"}} if guest else {}
    section = ""
    out_lines: list[str] = []
    for line in text.splitlines():
        sec_m = re.match(r"^\s*\[([^\]]+)\]", line)
        if sec_m:
            section = sec_m.group(1)
        key_m = re.match(r"^\s*([A-Za-z0-9_]+)\s*=", line)
        key = key_m.group(1) if key_m else ""
        if key in ("TrafficSpawnDistanceScale", "LODEngineThresholdScale"):
            out_lines.append(f"{key}=1.0")
        elif key and key in off.get(section, ()):
            out_lines.append(f"{key}=0")
        else:
            out_lines.append(line)
    return "\n".join(out_lines) + ("\n" if text.endswith("\n") or out_lines else "")


def set_ini_key(text: str, section: str, key: str, value: str) -> str:
    """Set key=value under [section] preserving comments and unrelated formatting."""
    lines = text.splitlines()
    sec_lower = section.lower()
    key_lower = key.lower()
    in_sec = False
    sec_found = False
    sec_end = len(lines)
    for idx, line in enumerate(lines):
        sec_m = re.match(r"^\s*\[([^\]]+)\]", line)
        if sec_m:
            if in_sec:
                sec_end = idx
                break
            if sec_m.group(1).strip().lower() == sec_lower:
                in_sec = True
                sec_found = True
            continue
        if in_sec:
            key_m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*=", line)
            if key_m and key_m.group(1).lower() == key_lower:
                lines[idx] = f"{key}={value}"
                return "\n".join(lines) + "\n"
    if sec_found:
        lines.insert(sec_end, f"{key}={value}")
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([f"[{section}]", f"{key}={value}"])
    return "\n".join(lines) + "\n"


def update_graphics_ini(existing_text: str | None, width: int, height: int) -> str:
    """Write or update Driver San Francisco's profile graphics.ini for windowed capture."""
    desired = {
        "fullscreen": "Fullscreen = 0",
        "vsync": "VSync = 0",
        "width": f"Width = {width}",
        "height": f"Height = {height}",
    }
    if not existing_text:
        return "\r\n".join(desired.values()) + "\r\n"
    seen: set[str] = set()
    out: list[str] = []
    for line in existing_text.splitlines():
        key_m = re.match(r"^\s*([A-Za-z0-9_]+)\s*=", line)
        k = key_m.group(1).lower() if key_m else ""
        if k in desired:
            out.append(desired[k])
            seen.add(k)
        else:
            out.append(line)
    for k, replacement in desired.items():
        if k not in seen:
            out.append(replacement)
    return "\r\n".join(out) + "\r\n"


def build_config_lua(job: dict[str, Any], *, has_build_ported: bool = False) -> str:
    """Build Common/UserLuaScripts/dsfcars/config.lua matching tools/wsb/guest/run-test.ps1."""
    fields: list[str] = []
    probe_ids = parse_int_list(job.get("probe_ids"))
    if probe_ids:
        fields.append("ids = { " + ", ".join(str(i) for i in probe_ids) + " }")
    traffic_ids = parse_int_list(job.get("traffic_ids"))
    if traffic_ids:
        fields.append("traffic = { " + ", ".join(str(i) for i in traffic_ids) + " }")
    if job.get("traffic"):
        fields.append("traffic_on = true")
    ahead_ids = parse_int_list(job.get("ahead_ids"))
    if ahead_ids:
        fields.append("ahead = { " + ", ".join(str(i) for i in ahead_ids) + " }")
    drive_seconds = int(job.get("drive_seconds") or 0)
    if drive_seconds:
        fields.append(f"drive = {drive_seconds}")
    hold_mph = parse_int_list(job.get("hold_mph"))
    if hold_mph:
        fields.append("hold_mph = { " + ", ".join(str(m) for m in hold_mph) + " }")
    _append_probe_flags(fields, job, has_build_ported=has_build_ported)
    return f"return {{ {', '.join(fields)} }}\n"


def _append_probe_flags(fields: list[str], job: dict[str, Any], *, has_build_ported: bool) -> None:
    for job_key, lua_key in (
        ("damage", "damage"),
        ("damage_panels", "damage_panels"),
        ("damage_side", "damage_side"),
        ("glass_ladder", "glass_ladder"),
    ):
        if job.get(job_key):
            fields.append(f"{lua_key} = true")
    palette = job.get("palette", -1)
    if palette is not None and int(palette) >= 0:
        fields.append(f"palette = {int(palette)}")
    if not job.get("ui") and not job.get("menu_keys"):
        fields.append("hide_ui = true")
    fields.append("wait_go = true")
    if has_build_ported:
        fields.append("register = { interesting = false }")
    views = parse_str_list(job.get("views"))
    if views:
        quoted = ", ".join(f'"{v}"' for v in views)
        fields.append(f"views = {{ {quoted} }}")
    if job.get("lights"):
        if job.get("lights_drive_only"):
            fields.append("lights = { dark = true, phases = false }")
        else:
            fields.append("lights = { dark = true }")
    if job.get("dyno"):
        fields.append(_build_dyno_lua_field(job))


def _build_dyno_lua_field(job: dict[str, Any]) -> str:
    dyno_runs = int(job.get("dyno_runs", 2))
    parts = [f"runs = {dyno_runs}"]
    dyno_start = str(job.get("dyno_start") or "").strip()
    if dyno_start:
        parts.append(f"start = {{ {dyno_start} }}")
    dyno_scan = str(job.get("dyno_scan") or "").strip()
    if dyno_scan:
        nums = [p.strip() for p in re.split(r"[;,]", dyno_scan) if p.strip()]
        parts.append("scan = { " + ", ".join(nums) + " }")
    dyno_keep = str(job.get("dyno_keep") or "").strip()
    if dyno_keep:
        keeps = [f'"{p.strip()}"' for p in dyno_keep.split(",") if p.strip()]
        parts.append("keep = { " + ", ".join(keeps) + " }")
    return "dyno = { " + ", ".join(parts) + " }"


def parse_ported_lua_names(ported_lua: Path) -> dict[int, str]:
    """Parse '[id] = { host = N, media = "...", name = "..." }' entries from ported.lua."""
    names: dict[int, str] = {}
    if not ported_lua.is_file():
        return names
    text = ported_lua.read_text(encoding="utf-8", errors="replace")
    for m in _PORTED_LUA_RE.finditer(text):
        car_id = int(m.group(1))
        names[car_id] = f"{m.group(4)} [{m.group(3)}] (ported, host {m.group(2)})"
    return names


def build_car_names(job_car_names: dict[str, str] | None, ported_lua: Path | None = None) -> dict[int, str]:
    names: dict[int, str] = {}
    for k, v in (job_car_names or {}).items():
        if str(k).isdigit():
            names[int(k)] = str(v)
    if ported_lua is not None:
        names.update(parse_ported_lua_names(ported_lua))
    return names


def validate_key_specs(menu_keys: str, quit_keys: str, dyno_keys: str, *, drive_key: str = "Up") -> None:
    if drive_key not in X11_KEYSYMS:
        known = " ".join(sorted(X11_KEYSYMS))
        raise ValueError(f"unknown drive_key '{drive_key}' (known: {known})")
    names: list[str] = []
    for combined in (menu_keys, quit_keys):
        for step in combined.split(","):
            key_name = step.split(":", 1)[0].strip()
            if key_name:
                names.append(key_name)
    for part in re.split(r"[;,]", dyno_keys):
        chord = part.split(":", 1)[0].strip()
        for key_name in chord.split("+"):
            key_name = key_name.strip()
            if key_name:
                names.append(key_name)
    for name in names:
        if name not in ("None", "Reload") and name not in X11_KEYSYMS:
            known = " ".join(sorted(X11_KEYSYMS))
            raise ValueError(f"unknown key '{name}' in menu_keys/dyno_keys (known: {known})")


class LogTailReader:
    """Byte-offset incremental line reader matching run-test.ps1 Read-LogTail (#1095)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.pos = 0

    def read_lines(self) -> list[str]:
        if not self.path.is_file():
            return []
        try:
            with self.path.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                if size < self.pos:
                    self.pos = 0
                if size <= self.pos:
                    return []
                fh.seek(self.pos)
                data = fh.read(size - self.pos)
        except OSError:
            return []
        cut = data.rfind(b"\n")
        if cut < 0:
            return []
        self.pos += cut + 1
        text = data[:cut].decode("utf-8", errors="replace")
        return [line.rstrip("\r") for line in text.split("\n")]


class ShotStateTracker:
    """Incremental parser for clonetest.lua '[dsfforza] shot N: id=.. view=..' lines."""

    def __init__(self, log_path: Path) -> None:
        self._reader = LogTailReader(log_path)
        self.state: dict[str, str] = {}

    def read(self) -> dict[str, str]:
        lines = self._reader.read_lines()
        if lines:
            text = "\n".join(lines)
            matches = list(_SHOT_LINE_RE.finditer(text))
            if matches:
                last = matches[-1]
                new_state: dict[str, str] = {"seq": last.group(1)}
                for pair in last.group(2).split(" "):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        if k:
                            new_state[k] = v
                self.state = new_state
        return dict(self.state)


def format_car_text(car_id: str, car_names: dict[int, str]) -> str | None:
    if not car_id or not car_id.isdigit():
        return None
    name = car_names.get(int(car_id))
    return f"ID {car_id} {name or '(no name)'}"


def format_shot_caption(
    name: str,
    before: dict[str, str],
    after: dict[str, str],
    car_names: dict[int, str],
    shot_label: str,
    driver_log: Path | None = None,
) -> str:
    parts = [Path(name).stem]
    if after.get("seq"):
        car = format_car_text(after.get("id", ""), car_names)
        if car:
            parts.append(car)
        elif after.get("probe"):
            parts.append(f"no car (probe ID {after['probe']} next)")
        else:
            parts.append("no car")
        parts.append(f"view {after.get('view', '')}")
        if before.get("seq") and before["seq"] != after["seq"]:
            was = f"ID {before['id']}" if before.get("id") else "no car"
            parts.append(f"changed during the shot (was {was}, view {before.get('view', '')})")
    else:
        fallback_id = _last_probe_id_in_log(driver_log)
        if fallback_id:
            parts.append(f"{format_car_text(fallback_id, car_names)} (from Driver.log, may lag)")
        else:
            parts.append("car unknown")
    parts.append(shot_label)
    return "  |  ".join(parts)


def _last_probe_id_in_log(driver_log: Path | None) -> str | None:
    if driver_log is None or not driver_log.is_file():
        return None
    try:
        text = driver_log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = list(_PROBE_ID_RE.finditer(text))
    return matches[-1].group(1) if matches else None


def load_caption_font(size: int = 13) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _truncate_caption(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "..."
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + ellipsis, font=font) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + ellipsis


def add_caption_strip(image: Image.Image, text: str, *, caption_px: int = CAPTION_PX) -> Image.Image:
    """Append a black caption strip of caption_px pixels below image with white text."""
    rgb = image.convert("RGB")
    w, h = rgb.size
    canvas = Image.new("RGB", (w, h + caption_px), (0, 0, 0))
    canvas.paste(rgb, (0, 0))
    draw = ImageDraw.Draw(canvas)
    font = load_caption_font(13)
    fitted = _truncate_caption(draw, text, font, max(20, w - 12))
    bbox = draw.textbbox((0, 0), fitted, font=font)
    text_h = bbox[3] - bbox[1]
    y = h + max(0, (caption_px - text_h) // 2) - bbox[1]
    draw.text((6, y), fitted, fill=(255, 255, 255), font=font)
    return canvas


# ---------------------------------------------------------------------------
# Game & profile staging
# ---------------------------------------------------------------------------


def normalize_packages(raw: Any) -> list[tuple[int, Path]]:
    out: list[tuple[int, Path]] = []
    if not raw:
        return out
    for item in raw:
        if isinstance(item, dict):
            out.append((int(item["id"]), Path(str(item["path"]))))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            out.append((int(item[0]), Path(str(item[1]))))
        else:
            raise ValueError(f"invalid package entry: {item!r}")
    return out


def stage_packages(game_dir: Path, packages: list[tuple[int, Path]]) -> list[dict[str, Any]]:
    """Stage per-car .sp / .dsfcar packages under dsfcars/cars/ and write cars.txt."""
    cars_dir = game_dir / "dsfcars" / "cars"
    cars_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    staged: list[dict[str, Any]] = []
    for car_id, src in packages:
        if not src.is_file():
            raise FileNotFoundError(f"package file not found: {src}")
        if src.suffix.lower() == ".dsfcar":
            dest_name = f"{car_id}_{src.stem}.sp"
            dest = cars_dir / dest_name
            unlink_if_exists(dest)
            with zipfile.ZipFile(src, "r") as zf, zf.open("car.sp") as zsrc, dest.open("wb") as zdst:
                shutil.copyfileobj(zsrc, zdst)
        else:
            dest_name = f"{car_id}_{src.name}"
            link_or_copy_unlinked(src, cars_dir / dest_name)
        lines.append(f"{car_id} dsfcars\\cars\\{dest_name}")
        staged.append({"id": car_id, "file": dest_name})
    write_text_unlinked(cars_dir / "cars.txt", "\r\n".join(lines) + "\r\n", encoding="ascii")
    return staged


def discover_build_files(archive: Path | None, job: dict[str, Any]) -> tuple[dict[str, Path], dict[str, Path]]:
    """Find build-adjacent Lua and game files (ported.lua, hud.lua, gui.sp, Fonts.fchunk, Locale)."""
    if job.get("archive_only"):
        return {}, {}
    build_lua: dict[str, Path] = {}
    build_overrides: dict[str, Path] = {}
    explicit = job.get("build_files") or {}
    if explicit:
        for key, raw_path in explicit.items():
            path = Path(str(raw_path))
            if not path.is_file():
                continue
            norm = key.replace("\\", "/").lower()
            if norm in ("dsfcars/ported.lua", "dngvehicles.lua"):
                build_lua["dsfcars/ported.lua"] = path
            elif norm in ("dsfcars/hud.lua", "hud.lua"):
                build_lua["dsfcars/hud.lua"] = path
            else:
                build_overrides[norm] = path
        return build_lua, build_overrides

    if archive is None or archive.name.lower() != "dngvehicles.sp":
        return {}, {}
    folder = archive.parent
    ported = folder / "dngvehicles.lua"
    if not ported.is_file():
        return {}, {}
    build_lua["dsfcars/ported.lua"] = ported
    gui = folder / "gui"
    if all((gui / req).is_file() for req in ("gui.sp", "Fonts.fchunk", "hud.lua")):
        build_lua["dsfcars/hud.lua"] = gui / "hud.lua"
        build_overrides["install/gui.sp"] = gui / "gui.sp"
        build_overrides["media/fonts.fchunk"] = gui / "Fonts.fchunk"
        locale_dir = gui / "Locale"
        if locale_dir.is_dir():
            for gf in locale_dir.rglob("global.fchunk"):
                build_overrides[f"locale/{gf.parent.name.lower()}/global.fchunk"] = gf
    return build_lua, build_overrides


def stage_overlay(
    game_dir: Path,
    overlay_dir: Path,
    protected_keys: set[str],
    *,
    probe: bool,
) -> dict[str, Any]:
    laid = 0
    kept: list[str] = []
    chained: str | None = None
    for src in sorted(overlay_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(overlay_dir).as_posix()
        rel_lower = rel.lower()
        if rel_lower == "plugins/drivernghook.asi":
            kept.append(rel)
            continue
        if probe and rel_lower == "common/userluascripts/bootstrap.lua":
            rel = "Common/UserLuaScripts/dsfcars/chained-bootstrap.lua"
            rel_lower = rel.lower()
            chained = str(src)
        dest = resolve_case_path(game_dir, rel)
        our_folder = rel_lower.startswith(("common/userluascripts/", "plugins/"))
        if rel_lower in protected_keys or (our_folder and dest.exists()):
            kept.append(rel)
            continue
        copy_file_unlinked(src, dest)
        laid += 1
    return {"path": str(overlay_dir), "files": laid, "keptOurs": kept, "chainedBootstrap": chained}


def _stage_enhanced_and_root_overrides(
    game_dir: Path,
    overrides: dict[str, Path],
    result: dict[str, Any],
    note: Any,
) -> None:
    ini_path = resolve_case_path(game_dir, "dsf_enhanced.ini")
    ini_overridden = "dsf_enhanced.ini" in overrides
    if ini_overridden:
        copy_file_unlinked(overrides["dsf_enhanced.ini"], ini_path)
        ini_source = str(overrides["dsf_enhanced.ini"])
    elif ini_path.is_file():
        original_ini = ini_path.read_text(encoding="utf-8", errors="replace")
        write_text_unlinked(ini_path, rewrite_enhanced_ini(original_ini, guest=True))
        ini_source = str(ini_path)
    else:
        ini_source = ""

    for key, src in overrides.items():
        if "/" not in key and key != "dsf_enhanced.ini":
            copy_file_unlinked(src, resolve_case_path(game_dir, key))
            note(f"root file {key} <- {src}")

    result["dsfEnhanced"] = {
        "asi": file_sha256(resolve_case_path(game_dir, "dsf_enhanced.asi")),
        "asiFrom": str(overrides.get("dsf_enhanced.asi", resolve_case_path(game_dir, "dsf_enhanced.asi"))),
        "ini": file_sha256(ini_path),
        "iniFrom": ini_source,
        "iniRewritten": not ini_overridden,
    }


def _stage_plugins_and_packages(
    game_dir: Path,
    job: dict[str, Any],
    archive_path: Path | None,
    *,
    extended: bool,
    result: dict[str, Any],
    note: Any,
) -> None:
    plugins_dir = game_dir / "plugins"
    if plugins_dir.exists():
        shutil.rmtree(plugins_dir)
    plugins_dir.mkdir(parents=True, exist_ok=True)

    asi_raw = job.get("asi")
    asi_path = Path(str(asi_raw)) if asi_raw else None
    if extended:
        _validate_v4_asi(asi_path)
    if asi_path is not None:
        if not asi_path.is_file():
            raise FileNotFoundError(f"plugin not found: {asi_path}")
        copy_file_unlinked(asi_path, plugins_dir / asi_path.name)
        ini_candidate = Path(str(job["asi_ini"])) if job.get("asi_ini") else asi_path.with_suffix(".ini")
        if ini_candidate.is_file():
            copy_file_unlinked(ini_candidate, plugins_dir / f"{asi_path.stem}.ini")

    if extended and archive_path is not None:
        link_or_copy_unlinked(archive_path, plugins_dir / "vehicles.sp")
        _update_dsfcars_ini(plugins_dir / "dsfcars.ini", "archive", "vehicle_archive", r"plugins\vehicles.sp")
        note(r"CHNK v4 staged as plugins\vehicles.sp beside vanilla Install\dngvehicles.sp")

    packages = normalize_packages(job.get("packages"))
    if packages:
        result["packages"] = stage_packages(game_dir, packages)
        _update_dsfcars_ini(plugins_dir / "dsfcars.ini", "archive", "packages", "1")
        note(f"staged {len(packages)} car package(s) in dsfcars/cars/cars.txt")


def _stage_user_lua(
    game_dir: Path,
    work_dir: Path,
    job: dict[str, Any],
    build_lua: dict[str, Path],
    lua_overrides: dict[str, Path],
) -> Path | None:
    user_lua = resolve_case_path(game_dir, "Common/UserLuaScripts")
    if user_lua.exists():
        shutil.rmtree(user_lua)
    user_lua.mkdir(parents=True, exist_ok=True)
    if not job.get("probe", True):
        return None
    lua_src = Path(str(job.get("lua_dir") or (work_dir / "lua")))
    if lua_src.is_dir():
        shutil.copytree(lua_src, user_lua, dirs_exist_ok=True)
    for rel, src in build_lua.items():
        copy_file_unlinked(src, resolve_case_path(user_lua, rel))
    for rel, src in lua_overrides.items():
        copy_file_unlinked(src, resolve_case_path(user_lua, rel))
    config_text = build_config_lua(job, has_build_ported="dsfcars/ported.lua" in build_lua)
    write_text_unlinked(user_lua / "dsfcars" / "config.lua", config_text, encoding="ascii")
    if job.get("lights"):
        write_text_unlinked(user_lua / "dsfcars" / "lightsync.lua", "return { phase = 0 }\r\n", encoding="ascii")
    ported_candidate = resolve_case_path(user_lua, "dsfcars/ported.lua")
    return ported_candidate if ported_candidate.is_file() else None


def _unlink_stale_root_artifacts(game_dir: Path) -> None:
    """Unlink root *.log, *.dmp, and *.dxvk-cache files so hardlinked base files are never written."""
    if not game_dir.is_dir():
        return
    for entry in game_dir.iterdir():
        if (entry.is_symlink() or entry.is_file()) and entry.suffix.lower() in (".log", ".dmp", ".dxvk-cache"):
            entry.unlink()


def stage_game_and_profile(
    job: dict[str, Any],
    work_dir: Path,
    result: dict[str, Any],
    note: Any,
) -> tuple[bool, Path | None]:
    """Stage /run_work/game and Wine profile. Returns (is_v4, ported_lua_path)."""
    game_dir = work_dir / "game"
    prefix_dir = work_dir / "prefix"
    _unlink_stale_root_artifacts(game_dir)

    overrides: dict[str, Path] = {
        k.replace("\\", "/").strip().lower(): Path(str(v)) for k, v in (job.get("overrides") or {}).items()
    }
    _stage_enhanced_and_root_overrides(game_dir, overrides, result, note)

    archive_raw = job.get("archive")
    archive_path = Path(str(archive_raw)) if archive_raw else None
    extended = False
    if archive_path is not None and not job.get("use_vanilla"):
        if not archive_path.is_file():
            raise FileNotFoundError(f"archive not found: {archive_path}")
        result["archiveSize"] = archive_path.stat().st_size
        extended = is_chnk_v4(archive_path)
        if not extended:
            overrides["install/dngvehicles.sp"] = archive_path

    build_lua, build_overrides = discover_build_files(archive_path, job)
    lua_overrides: dict[str, Path] = {
        k.replace("\\", "/").strip().lower(): Path(str(v)) for k, v in (job.get("lua_files") or {}).items()
    }
    for k in list(build_lua):
        if k.lower() in lua_overrides:
            del build_lua[k]
    build_files_used = [str(v) for k, v in build_overrides.items() if k not in overrides]
    for k, v in build_overrides.items():
        overrides.setdefault(k, v)
    build_files_used.extend(str(v) for v in build_lua.values())
    result["buildFiles"] = build_files_used

    for key, src in overrides.items():
        if "/" in key:
            link_or_copy_unlinked(src, resolve_case_path(game_dir, key))

    _stage_plugins_and_packages(game_dir, job, archive_path, extended=extended, result=result, note=note)
    ported_lua = _stage_user_lua(game_dir, work_dir, job, build_lua, lua_overrides)
    if ported_lua is None and archive_path is not None and archive_path.name.lower() == "dngvehicles.sp":
        sibling_lua = archive_path.parent / "dngvehicles.lua"
        if sibling_lua.is_file():
            ported_lua = sibling_lua

    overlay_raw = job.get("overlay")
    if overlay_raw and Path(str(overlay_raw)).is_dir():
        protected = set(overrides) | {"install/dngvehicles.sp", "dsf_enhanced.ini", "dsf_enhanced.asi"}
        result["overlay"] = stage_overlay(
            game_dir, Path(str(overlay_raw)), protected, probe=bool(job.get("probe", True))
        )

    _stage_profile(prefix_dir, job, result, note)
    return extended, ported_lua


def _validate_v4_asi(asi_path: Path | None) -> None:
    if asi_path is None or asi_path.name.lower() != "dsfcars.asi" or not asi_path.is_file():
        raise RunFailureError("CHNK v4 needs -Asi dsfcars.asi with archive.vehicle_buffer_v1")
    if b"archive.vehicle_buffer_v1" not in asi_path.read_bytes():
        raise RunFailureError("CHNK v4 needs -Asi with archive.vehicle_buffer_v1")


def _update_dsfcars_ini(ini_path: Path, section: str, key: str, value: str) -> None:
    existing = ini_path.read_text(encoding="utf-8", errors="replace") if ini_path.is_file() else ""
    write_text_unlinked(ini_path, set_ini_key(existing, section, key, value))


def _stage_profile(prefix_dir: Path, job: dict[str, Any], result: dict[str, Any], note: Any) -> None:
    doc_dir = prefix_dir / "drive_c" / "users" / "root" / "Documents" / "Ubisoft" / "Driver San Francisco"
    doc_dir.mkdir(parents=True, exist_ok=True)
    width, height = parse_resolution(str(job.get("resolution") or "1280x720"))
    gfx_ini = doc_dir / "graphics.ini"
    existing = gfx_ini.read_text(encoding="utf-8", errors="replace") if gfx_ini.is_file() else None
    write_text_unlinked(gfx_ini, update_graphics_ini(existing, width, height))

    save_in_raw = job.get("save_in")
    if save_in_raw:
        save_in = Path(str(save_in_raw))
        if not (save_in / "autosave.dat").is_file():
            raise RunFailureError(f"save_in has no autosave.dat: {save_in}")
        saves_dir = doc_dir / "reloaded" / "savegames"
        saves_dir.mkdir(parents=True, exist_ok=True)
        for existing_file in saves_dir.iterdir():
            if existing_file.is_file():
                existing_file.unlink()
        staged_names: list[str] = []
        for src in sorted(save_in.iterdir()):
            if src.is_file():
                copy_file_unlinked(src, saves_dir / src.name)
                staged_names.append(src.name)
        result["saveIn"] = staged_names
        note(f"save staged from {save_in}: {', '.join(staged_names)}")


# ---------------------------------------------------------------------------
# Runtime harness (Xvfb, Wine, xdotool, screenshots, observe loop)
# ---------------------------------------------------------------------------


class WineHarness:
    """Controls Xvfb, Wine Driver.exe, xdotool input, screenshots, and probe loops."""

    def __init__(self, job: dict[str, Any], work_dir: Path) -> None:
        self.job = job
        self.work_dir = work_dir
        self.game_dir = work_dir / "game"
        self.prefix_dir = work_dir / "prefix"
        self.out_dir = work_dir / "out"
        self.out_dir.mkdir(parents=True, exist_ok=True)

        self.started = time.monotonic()
        self.events: list[dict[str, Any]] = []
        self.shot_captions: dict[str, str] = {}
        self.caption_shots = False
        self.car_names: dict[int, str] = {}
        self.shot_tracker = ShotStateTracker(self.game_dir / "Driver.log")
        self.log_tail = LogTailReader(self.game_dir / "Driver.log")

        self.display = ":99"
        self.tap_ms = int(job.get("tap_ms") or 120)
        self.shot_label = str(job.get("shot_label") or job.get("archive_name") or job.get("archive") or "vanilla")
        self.xvfb_proc: subprocess.Popen[bytes] | None = None
        self.wine_proc: subprocess.Popen[bytes] | None = None
        self.wine_env: dict[str, str] = {}

        self.shot_counter = 0
        self.menu_round = 0
        self.menu_done = False
        self.run_one: dict[str, list[tuple[int, float]]] = {}
        self.dyno_done: set[str] = set()
        self.dyno_queue: deque[str] = deque()

        archive_display = str(job.get("archive_name") or job.get("archive") or "vanilla")
        self.result: dict[str, Any] = {
            "archive": archive_display,
            "hook": False,
            "probe": bool(job.get("probe", True)),
            "stage": "start",
            "crashed": False,
            "error": None,
        }

    def note(self, message: str) -> None:
        elapsed = round(time.monotonic() - self.started, 1)
        wall = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.events.append({"t": elapsed, "wall": wall, "message": message})
        (self.out_dir / "events.json").write_text(json.dumps(self.events, indent=2) + "\n", encoding="utf-8")

    def _x_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["DISPLAY"] = self.display
        return env

    def focus_game(self) -> None:
        res = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", "Driver"],
            env=self._x_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        wids = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        if wids:
            subprocess.run(
                ["xdotool", "windowactivate", wids[0]],
                env=self._x_env(),
                capture_output=True,
                check=False,
            )

    def tap_key(self, key: str, *, delay_ms: int | None = None) -> None:
        sym = X11_KEYSYMS.get(key, key)
        ms = self.tap_ms if delay_ms is None else delay_ms
        self.focus_game()
        subprocess.run(
            ["xdotool", "key", "--delay", str(ms), sym],
            env=self._x_env(),
            capture_output=True,
            check=False,
        )

    def hold_key(self, key: str) -> None:
        sym = X11_KEYSYMS.get(key, key)
        self.focus_game()
        subprocess.run(["xdotool", "keydown", sym], env=self._x_env(), capture_output=True, check=False)

    def release_key(self, key: str) -> None:
        sym = X11_KEYSYMS.get(key, key)
        subprocess.run(["xdotool", "keyup", sym], env=self._x_env(), capture_output=True, check=False)

    def save_shot(self, name: str) -> None:
        dest = self.out_dir / name
        caption = self.caption_shots and not name.startswith("menu-")
        before = self.shot_tracker.read() if caption else {}
        tmp_raw = self.out_dir / f".raw-{name}"
        try:
            proc = subprocess.run(
                ["import", "-window", "root", str(tmp_raw)],
                env=self._x_env(),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0 or not tmp_raw.is_file():
                self.note(f"screenshot {name} failed: {proc.stderr.strip() or proc.returncode}")
                return
            if caption:
                after = self.shot_tracker.read()
                text = format_shot_caption(
                    name,
                    before,
                    after,
                    self.car_names,
                    self.shot_label,
                    self.game_dir / "Driver.log",
                )
                self.shot_captions[name] = text
                with Image.open(tmp_raw) as img:
                    captioned = add_caption_strip(img, text, caption_px=CAPTION_PX)
                captioned.save(dest, format="PNG")
                tmp_raw.unlink(missing_ok=True)
            else:
                tmp_raw.replace(dest)
        except (OSError, subprocess.SubprocessError) as exc:
            tmp_raw.unlink(missing_ok=True)
            self.note(f"screenshot {name} failed: {exc}")

    def _start_xvfb_and_wine(self) -> None:
        self.result["stage"] = "launch"
        width, height = parse_resolution(str(self.job.get("resolution") or "1280x720"))
        with (self.out_dir / "xvfb.log").open("wb") as xvfb_log:
            self.xvfb_proc = subprocess.Popen(
                [
                    "Xvfb",
                    self.display,
                    "-screen",
                    "0",
                    f"{width}x{height}x24",
                    "-ac",
                    "+extension",
                    "GLX",
                    "+render",
                    "-noreset",
                ],
                stdout=xvfb_log,
                stderr=subprocess.STDOUT,
            )
        time.sleep(1.5)
        if self.xvfb_proc.poll() is not None:
            raise RunFailureError(f"Xvfb exited early (code {self.xvfb_proc.returncode})")

        dxvk_cache = self.prefix_dir / "dxvk-cache"
        dxvk_cache.mkdir(parents=True, exist_ok=True)
        self.wine_env = dict(os.environ)
        self.wine_env["DISPLAY"] = self.display
        self.wine_env.setdefault("VK_ICD_FILENAMES", "/usr/share/vulkan/icd.d/lvp_icd.json")
        self.wine_env["WINEARCH"] = "win32"
        self.wine_env["WINEPREFIX"] = str(self.prefix_dir)
        self.wine_env["WINEDEBUG"] = "-all"
        self.wine_env["WINEDLLOVERRIDES"] = "winedbg.exe=d"
        self.wine_env["DXVK_STATE_CACHE_PATH"] = str(dxvk_cache)
        self.wine_env["DXVK_LOG_LEVEL"] = "none"
        self.wine_env.setdefault("LP_NUM_THREADS", "10")

        with (
            (self.out_dir / "wine_stdout.log").open("wb") as stdout_fh,
            (self.out_dir / "wine_stderr.log").open("wb") as stderr_fh,
        ):
            self.wine_proc = subprocess.Popen(
                ["wine", "Driver.exe"],
                cwd=self.game_dir,
                env=self.wine_env,
                stdout=stdout_fh,
                stderr=stderr_fh,
            )
        time.sleep(2.0)
        if self.wine_proc.poll() is not None:
            self.result["crashed"] = True
            raise RunFailureError(f"Driver exited during startup (code {self.wine_proc.returncode})")
        self.note("window up")

    def _world_ready(self, *, driver_offset: int = 0, enhanced_offset: int = 0) -> bool:
        driver_log = self.game_dir / "Driver.log"
        if driver_log.is_file():
            try:
                with driver_log.open("rb") as fh:
                    fh.seek(driver_offset)
                    chunk = fh.read().decode("utf-8", errors="replace")
                if "[dsfforza] zap level" in chunk:
                    return True
            except OSError:
                pass
        enhanced_log = self.game_dir / "dsf_enhanced.log"
        if enhanced_log.is_file():
            try:
                with enhanced_log.open("rb") as fh:
                    fh.seek(enhanced_offset)
                    chunk = fh.read().decode("utf-8", errors="replace")
                if _TRAFFIC_ENABLED_RE.search(chunk):
                    return True
            except OSError:
                pass
        return False

    def _enter_story_world(
        self,
        *,
        shot_prefix: str = "frontend",
        driver_offset: int = 0,
        enhanced_offset: int = 0,
    ) -> int:
        story_seconds = int(self.job.get("story_seconds") or 900)
        story_start = time.monotonic()
        deadline = story_start + story_seconds
        pulses = 0
        time.sleep(4.0)
        while not self._world_ready(driver_offset=driver_offset, enhanced_offset=enhanced_offset):
            if self.wine_proc is not None and self.wine_proc.poll() is not None:
                code = self.wine_proc.returncode
                self.result["crashed"] = True
                self.result["exitCode"] = code
                raise RunFailureError(f"Driver exited in the frontend (code {code})")
            if time.monotonic() >= deadline:
                raise RunFailureError(f"Story world not ready after {story_seconds} s ({pulses} Enter presses)")
            self.tap_key("Enter")
            pulses += 1
            if pulses % 5 == 0:
                self.save_shot(f"{shot_prefix}-{pulses:02d}.png")
            for _ in range(16):
                if self._world_ready(driver_offset=driver_offset, enhanced_offset=enhanced_offset):
                    break
                time.sleep(0.25)
        self.result["storySeconds"] = round(time.monotonic() - story_start)
        return pulses

    def _resume_paused_world(self) -> None:
        pause_quiet = int(self.job.get("pause_quiet_seconds") or 20)
        reader = LogTailReader(self.game_dir / "Driver.log")
        start = time.monotonic()
        last_line = start
        presses = 0
        while time.monotonic() - start < 180:
            time.sleep(1.0)
            lines = reader.read_lines()
            text = "\n".join(lines)
            if _UNPAUSE_GO_RE.search(text):
                if presses:
                    self.note(f"unpause: the probe goes on after {presses} Esc")
                return
            if "[dsfforza] " in text:
                last_line = time.monotonic()
                continue
            if time.monotonic() - last_line < pause_quiet:
                continue
            if (self.wine_proc is not None and self.wine_proc.poll() is not None) or presses >= 4:
                return
            presses += 1
            self.result["unpause"] = presses
            self.save_shot(f"paused-{presses:02d}.png")
            self.tap_key("Esc")
            self.note(f"unpause: no probe line for {pause_quiet} s after the go; Esc ({presses})")
            last_line = time.monotonic()
        self.note("unpause: the probe never said it saw the go")

    def _set_light_sync(self, phase: int) -> bool:
        sync_path = resolve_case_path(self.game_dir, "Common/UserLuaScripts/dsfcars/lightsync.lua")
        text = f"return {{ phase = {phase} }}\r\n"
        for attempt in range(1, 101):
            try:
                write_text_unlinked(sync_path, text, encoding="ascii")
            except OSError:
                time.sleep(0.05)
            else:
                if attempt > 1:
                    self.note(f"lights: lightsync.lua phase {phase} written after {attempt} tries")
                return True
        self.note(f"lights: lightsync.lua phase {phase} NOT written")
        return False

    def _invoke_light_keys(self, car_id: int, tag: str) -> None:
        held: list[str] = []
        try:
            for names, duration, shots in LIGHT_DRIVE_STEPS:
                want = [] if names == "None" else names.split("+")
                held = self._sync_held_keys(held, want)
                t0 = time.monotonic()
                for at_sec, suffix in shots:
                    wait = at_sec - (time.monotonic() - t0)
                    if wait > 0:
                        time.sleep(wait)
                    shot_name = f"lights-{car_id}-{tag}{suffix}.png"
                    self.save_shot(shot_name)
                    self.note(f"lights: {shot_name} ({names})")
                rem = duration - (time.monotonic() - t0)
                if rem > 0:
                    time.sleep(rem)
        finally:
            self._release_all(held)

    def _invoke_light_phases(self, car_id: int, count: int, *, no_drive: bool) -> None:
        if not no_drive:
            for sync_code, tag in ((90, "d"), (91, "n")):
                self._set_light_sync(sync_code)
                time.sleep(3.0)
                self._invoke_light_keys(car_id, tag)
        for k in range(1, count + 1):
            self._set_light_sync(k)
            time.sleep(3.0)
            self.save_shot(f"lights-{car_id}-{k:02d}a.png")
            time.sleep(0.7)
            self.save_shot(f"lights-{car_id}-{k:02d}b.png")
            self.note(f"lights: id {car_id} phase {k} of {count}")
        self._set_light_sync(-1)
        time.sleep(2.0)

    def _sync_held_keys(self, held: list[str], want: list[str]) -> list[str]:
        for k in held:
            if k not in want:
                self.release_key(k)
        for k in want:
            if k not in held:
                self.hold_key(k)
        return list(want)

    def _release_all(self, held: list[str]) -> None:
        for k in held:
            self.release_key(k)

    def _get_step_seconds(self, text: str, car_id: str) -> float:
        if not text.startswith("@"):
            return float(text)
        target = float(text[1:])
        trace = self.run_one.get(car_id)
        if not trace:
            return 5.0
        start_tick: int | None = None
        for tick, speed_ms in trace:
            if speed_ms <= 1.0:
                start_tick = tick
            elif start_tick is not None and speed_ms * 2.23694 >= target:
                return (tick - start_tick) * 0.008
        return 5.0

    def _invoke_key_steps(self, schedule: str, car_id: str, shot_seconds: int) -> None:
        held: list[str] = []
        try:
            for step in schedule.split(","):
                names, raw_sec = step.split(":", 1)
                duration = self._get_step_seconds(raw_sec.strip(), car_id)
                want = [] if names.strip() == "None" else [k.strip() for k in names.split("+") if k.strip()]
                held = self._sync_held_keys(held, want)
                until = time.monotonic() + duration
                if duration >= shot_seconds:
                    self.shot_counter += 1
                    name = f"observe-{self.shot_counter:02d}.png"
                    self.save_shot(name)
                    self.note(f"{name} ({names})")
                while time.monotonic() < until:
                    time.sleep(0.02)
        finally:
            self._release_all(held)

    def _invoke_key_hold(self, key: str, seconds: float, what: str, shot_seconds: int) -> None:
        if seconds <= 0:
            return
        until = time.monotonic() + seconds
        next_shot = time.monotonic() + shot_seconds
        try:
            self.hold_key(key)
            while time.monotonic() < until:
                if time.monotonic() >= next_shot:
                    self.shot_counter += 1
                    name = f"observe-{self.shot_counter:02d}.png"
                    self.save_shot(name)
                    self.note(f"{name} ({what})")
                    next_shot = time.monotonic() + shot_seconds
                time.sleep(0.25)
        finally:
            self.release_key(key)

    def _collect_dyno_ready(self) -> None:
        for line in self.log_tail.read_lines():
            if _DYNO_READY_RE.search(line):
                self.dyno_queue.append(line.strip())
            else:
                m = _DYNO_TRACE_RE.search(line)
                if m:
                    self.run_one.setdefault(m.group(1), []).append((int(m.group(2)), float(m.group(3))))

    def _step_menu(self, menu_keys: str, menu_trigger: str, menu_rounds: int, quit_keys: str) -> bool:
        lines = self.log_tail.read_lines()
        reloaded = False
        if any(re.search(menu_trigger, line) for line in lines):
            self.menu_round += 1
            self.menu_done = self.menu_round >= menu_rounds
            time.sleep(3.0)
            menu_name = f"menu{self.menu_round}" if self.menu_round > 1 else "menu"
            menu_shot = 0
            self.save_shot(f"{menu_name}-{menu_shot:02d}.png")
            for step in menu_keys.split(","):
                parts = step.split(":", 1)
                key_name = parts[0].strip()
                wait_s = float(parts[1]) if len(parts) > 1 and parts[1].strip() else 1.5
                if key_name == "Reload":
                    self._handle_menu_reload(quit_keys)
                    reloaded = True
                    continue
                self.tap_key(key_name)
                time.sleep(wait_s)
                menu_shot += 1
                self.save_shot(f"{menu_name}-{menu_shot:02d}.png")
                self.note(f"menu: {key_name} -> {menu_name}-{menu_shot:02d}.png")
        return reloaded

    def _handle_menu_reload(self, quit_keys: str) -> None:
        if quit_keys:
            for quit_shot, qstep in enumerate(quit_keys.split(","), start=1):
                qparts = qstep.split(":", 1)
                qkey = qparts[0].strip()
                qwait = float(qparts[1]) if len(qparts) > 1 and qparts[1].strip() else 1.5
                self.tap_key(qkey)
                time.sleep(qwait)
                self.save_shot(f"quit{self.menu_round}-1-{quit_shot:02d}.png")
            self.note(f"menu: quit keys sent (round {self.menu_round})")
        dlog = self.game_dir / "Driver.log"
        elog = self.game_dir / "dsf_enhanced.log"
        doff = dlog.stat().st_size if dlog.is_file() else 0
        eoff = elog.stat().st_size if elog.is_file() else 0
        again = self._enter_story_world(
            shot_prefix=f"reload{self.menu_round}-frontend",
            driver_offset=doff,
            enhanced_offset=eoff,
        )
        self.note(f"menu: story world ready again after {again} presses (round {self.menu_round})")
        self.result["reloads"] = 1 + int(self.result.get("reloads") or 0)

    def _step_lights(self) -> None:
        for line in self.log_tail.read_lines():
            m = _LIGHTS_READY_RE.search(line)
            if m:
                self.note(f"lights: {line.strip()}")
                self._invoke_light_phases(int(m.group(1)), int(m.group(2)), no_drive="(no drive)" in line)
        self.shot_counter += 1
        self.save_shot(f"observe-{self.shot_counter:02d}.png")

    def _check_driver_alive(self) -> None:
        if self.wine_proc is not None and self.wine_proc.poll() is not None:
            code = self.wine_proc.returncode
            self.result["exitCode"] = code
            self.result["crashed"] = True
            raise RunFailureError(f"Driver exited while observing (code {code})")

    def _probe_finished(self, driver_log: Path, *, probe: bool, menu_keys: str) -> bool:
        if not probe or (menu_keys and not self.menu_done) or not driver_log.is_file():
            return False
        text = driver_log.read_text(encoding="utf-8", errors="replace")
        if _DONE_OR_ERROR_RE.search(text):
            time.sleep(5.0)
            self.save_shot("probe-finished.png")
            return True
        return False

    def _run_observe_loop(self) -> None:
        self.result["stage"] = "observe"
        probe = bool(self.job.get("probe", True))
        menu_keys = str(self.job.get("menu_keys") or "")
        menu_trigger = str(self.job.get("menu_trigger") or r"garage\.enterGarage: true")
        menu_rounds = int(self.job.get("menu_rounds") or 1)
        quit_keys = str(self.job.get("quit_keys") or "")
        dyno_keys = str(self.job.get("dyno_keys") or "")
        drive_key = str(self.job.get("drive_key") or "Up")
        validate_key_specs(menu_keys, quit_keys, dyno_keys, drive_key=drive_key)

        if probe:
            self.caption_shots = True
            self.result["shotCaptionPx"] = CAPTION_PX
            self.result["ui"] = "shown" if (self.job.get("ui") or menu_keys) else "hidden"

        wait_seconds = int(self.job.get("wait_seconds") or 60)
        shot_seconds = int(self.job.get("shot_seconds") or 10)
        burst_shots = max(1, int(self.job.get("burst_shots") or 1))
        drive_seconds = int(self.job.get("drive_seconds") or 0)
        hold_mph = parse_int_list(self.job.get("hold_mph"))
        brake_seconds = int(self.job.get("brake_seconds") or 6)

        deadline = time.monotonic() + wait_seconds
        cockpits = 0
        hold_until: float | None = None
        driver_log = self.game_dir / "Driver.log"

        try:
            while time.monotonic() < deadline:
                time.sleep(shot_seconds)
                self._check_driver_alive()
                if menu_keys and not self.menu_done:
                    if self._step_menu(menu_keys, menu_trigger, menu_rounds, quit_keys):
                        deadline = time.monotonic() + wait_seconds
                    self.shot_counter += 1
                    self.save_shot(f"observe-{self.shot_counter:02d}.png")
                elif self.job.get("lights") and probe:
                    self._step_lights()
                elif self.job.get("dyno") and probe:
                    self._step_dyno(drive_key, drive_seconds, brake_seconds, dyno_keys, shot_seconds)
                elif (drive_seconds > 0 or hold_mph) and probe:
                    cockpits, hold_until = self._step_drive(
                        driver_log, drive_key, drive_seconds, burst_shots, cockpits, hold_until
                    )
                else:
                    self._step_default_observe(driver_log, probe=probe)
                if self._probe_finished(driver_log, probe=probe, menu_keys=menu_keys):
                    break
        finally:
            if hold_until is not None:
                self.release_key(drive_key)
        self.result["stage"] = "finished"

    def _step_dyno(
        self,
        drive_key: str,
        drive_seconds: int,
        brake_seconds: int,
        dyno_keys: str,
        shot_seconds: int,
    ) -> None:
        self._collect_dyno_ready()
        self.shot_counter += 1
        self.save_shot(f"observe-{self.shot_counter:02d}.png")
        while self.dyno_queue:
            ready = self.dyno_queue.popleft()
            m = _DYNO_READY_RE.search(ready)
            run_key = f"{m.group(1)} r{m.group(2)}" if m else ready
            if run_key in self.dyno_done:
                self.note(f"dyno: {run_key} again (re-placed), keys already sent")
                continue
            self.dyno_done.add(run_key)
            self.note(f"dyno: {ready}; throttle {drive_seconds} s, brake {brake_seconds} s")
            if dyno_keys:
                runs = dyno_keys.split(";")
                k = int(m.group(2)) if m else 1
                car_id = m.group(1) if m else ""
                schedule = runs[(k - 1) % len(runs)]
                self.note(f"dyno keys: {schedule}")
                self._invoke_key_steps(schedule, car_id, shot_seconds)
            else:
                self._invoke_key_hold(drive_key, drive_seconds, "throttle", shot_seconds)
                self._invoke_key_hold("Down", brake_seconds, "brake", shot_seconds)
            self.note("dyno: keys released")
            self._collect_dyno_ready()

    def _step_drive(
        self,
        driver_log: Path,
        drive_key: str,
        drive_seconds: int,
        burst_shots: int,
        cockpits: int,
        hold_until: float | None,
    ) -> tuple[int, float | None]:
        lines = driver_log.read_text(encoding="utf-8", errors="replace").splitlines() if driver_log.is_file() else []
        driving = [ln for ln in lines if re.search(r"\[dsfforza\] id (\d+): PLAYER IS DRIVING IT", ln)]
        cockpit_views = [ln for ln in lines if re.search(r"\[dsfforza\] id (\d+): cockpit view on", ln)]
        if drive_seconds > 0 and len(driving) > len(cockpit_views):
            if hold_until is None or hold_until < float("inf"):
                self.note(f"throttle ({drive_key}) on: {driving[-1].strip()}")
            hold_until = float("inf")
        elif drive_seconds > 0 and len(cockpit_views) > cockpits:
            cockpits = len(cockpit_views)
            hold_until = time.monotonic() + drive_seconds
            self.note(f"throttle ({drive_key}) held {drive_seconds} s more: {cockpit_views[-1].strip()}")
        if hold_until is not None:
            if time.monotonic() < hold_until:
                self.hold_key(drive_key)
            else:
                self.release_key(drive_key)
                hold_until = None
                self.note("throttle released")
        speeds = [ln for ln in lines if re.search(r"\[dsfforza\] id \d+: (cockpit t\d+ speed|holding)", ln)]
        self.shot_counter += 1
        name = f"observe-{self.shot_counter:02d}.png"
        self.save_shot(name)
        for b in range(2, burst_shots + 1):
            self.save_shot(f"observe-{self.shot_counter:02d}-b{b}.png")
        suffix = (" (throttle)" if hold_until is not None else "") + (f" {speeds[-1].strip()}" if speeds else "")
        self.note(f"{name}{suffix}")
        return cockpits, hold_until

    def _step_default_observe(self, driver_log: Path, *, probe: bool) -> None:
        self.shot_counter += 1
        name = f"observe-{self.shot_counter:02d}.png"
        self.save_shot(name)
        probe_line = ""
        if probe and driver_log.is_file():
            text = driver_log.read_text(encoding="utf-8", errors="replace")
            matches = [ln.strip() for ln in text.splitlines() if _PROBE_ID_RE.search(ln)]
            if matches:
                probe_line = re.sub(r"^\[Lua\] \[dsfforza\] ", "", matches[-1])
        self.note(f"{name} {probe_line}".rstrip())

    def _stop_processes(self) -> None:
        for proc in (self.wine_proc, self.xvfb_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if self.wine_env:
            subprocess.run(["wineserver", "-k"], env=self.wine_env, capture_output=True, check=False)

    def _collect_logs_and_saves(self) -> None:
        for log_name in ("Driver.log", "dsf_enhanced.log"):
            src = self.game_dir / log_name
            if src.is_file():
                copy_file_unlinked(src, self.out_dir / log_name)
        plugins_dir = self.game_dir / "plugins"
        if plugins_dir.is_dir():
            for plog in plugins_dir.glob("*.log"):
                copy_file_unlinked(plog, self.out_dir / plog.name)

        saves_src = (
            self.prefix_dir
            / "drive_c"
            / "users"
            / "root"
            / "Documents"
            / "Ubisoft"
            / "Driver San Francisco"
            / "reloaded"
            / "savegames"
        )
        if (self.job.get("asi") or self.job.get("copy_save") or self.job.get("save_in")) and saves_src.is_dir():
            save_out = self.out_dir / "save"
            save_out.mkdir(parents=True, exist_ok=True)
            names = [sf.name for sf in sorted(saves_src.iterdir()) if sf.is_file()]
            for sf_name in names:
                copy_file_unlinked(saves_src / sf_name, save_out / sf_name)
            self.result["saveOut"] = names

    def _cleanup_and_collect(self) -> None:
        self._stop_processes()
        self._collect_logs_and_saves()
        driver_log_out = self.out_dir / "Driver.log"
        if driver_log_out.is_file():
            lines = driver_log_out.read_text(encoding="utf-8", errors="replace").splitlines()
            api = [ln[len("[Lua] [dsfapi]\t") :] for ln in lines if ln.startswith("[Lua] [dsfapi]\t")]
            if api:
                (self.out_dir / "dsfforza-lua-api.tsv").write_text(
                    "\n".join(["kind\tlibrary\tname\tdocs", *api]) + "\n", encoding="utf-8"
                )
            self.result["probeLines"] = [ln.strip() for ln in lines if "[dsfforza] " in ln]
        else:
            self.result["probeLines"] = []

        self.result["running"] = False
        self.result["seconds"] = round(time.monotonic() - self.started, 1)
        if self.shot_captions:
            self.result["shots"] = self.shot_captions
        (self.out_dir / "result.json").write_text(json.dumps(self.result, indent=2) + "\n", encoding="utf-8")

    def _verify_v4_opened(self) -> None:
        dsf_log = self.game_dir / "plugins" / "dsfcars.log"
        opened = dsf_log.is_file() and "(vehicle root v4)" in dsf_log.read_text(encoding="utf-8", errors="replace")
        self.result["vehicleArchiveOpened"] = opened
        if not opened:
            raise RunFailureError(
                r"The plugin did not confirm opening the staged vehicle root v4. Check plugins\dsfcars.log."
            )
        self.note("plugin confirmed vehicle root v4")

    def _execute(self) -> None:
        self.note("run-test started")
        extended, ported_lua = stage_game_and_profile(self.job, self.work_dir, self.result, self.note)
        if self.job.get("probe", True):
            self.car_names = build_car_names(self.job.get("car_names"), ported_lua)
        self.note("run folder built")

        self._start_xvfb_and_wine()
        self.result["stage"] = "story"
        pulses = self._enter_story_world()
        self.result["enterPresses"] = pulses
        self.note(f"story world ready after {pulses} presses")

        if extended:
            self._verify_v4_opened()

        time.sleep(8.0)
        self.save_shot("story.png")

        zoom_presses = int(self.job.get("zoom_presses") or 0)
        for z in range(1, zoom_presses + 1):
            self.tap_key("Up", delay_ms=250)
            time.sleep(4.0)
            self.save_shot(f"zoom-{z:02d}.png")
        if zoom_presses:
            self.note(f"pressed Up {zoom_presses} times")

        if self.job.get("probe", True):
            go_lua = resolve_case_path(self.game_dir, "Common/UserLuaScripts/dsfcars/go.lua")
            write_text_unlinked(go_lua, "return { go = 1 }\r\n", encoding="ascii")
            self.note("probe go")
            self._resume_paused_world()

        self._run_observe_loop()

    def run(self) -> int:
        try:
            self._execute()
        except (RunFailureError, OSError, ValueError, subprocess.SubprocessError) as exc:
            self.result["error"] = str(exc)
            self.note(f"error: {exc}")
            return 1
        else:
            return 0
        finally:
            self._cleanup_and_collect()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: run_test.py <job.json>", file=sys.stderr)
        return 2
    job_path = Path(argv[1])
    job = json.loads(job_path.read_text(encoding="utf-8-sig"))
    work_dir = Path(str(job.get("work_dir") or "/run_work"))
    return WineHarness(job, work_dir).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
