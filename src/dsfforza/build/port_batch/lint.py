"""Lint cars in the merged archive or its in-memory equivalent."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import _fs, gentle
from dsfforza.build.port_batch.runtime import LINT_RAM


def plain_glass(car: dict) -> bool:
    """True when the car's converted cockpit has interior glass but no window that
    took crack lines and shards (glass.InteriorGlass leaves lamp covers and small panes
    as surface only: open race cars and roadsters; and windows the host interior has
    none for), as its cockpit report says. Reports from before #459 say "crack_m"."""
    interior = (car.get("cockpit") or {}).get("interior")
    windows = interior.get("glass_windows") if isinstance(interior, dict) else None
    return bool(windows) and not any("host_window" in w or "crack_m" in w for w in windows.values())


LINT_GROUP = 64  # cars per lint process at least: each reads the whole archive's tables first (~20 s)
LINT_IN_PROCESS_MAX = 16  # small batches lint in-process to avoid subprocess startup (~1 s)
_VANILLA_LINT_MAGIC = b"DLNT\x01"
_VANILLA_LINT_MEMO: dict[tuple[str, int, int], dict] = {}


def _vanilla_lint_cache_path() -> Path:
    cache_root = (
        Path(os.environ["DSFFORZA_CACHE_DIR"]) if os.environ.get("DSFFORZA_CACHE_DIR") else REPO / "out" / "cache"
    )
    return cache_root / "vanilla-lint-v1.bin"


_VANILLA_LINT_HDR = struct.Struct("<IQIq")


def _pack_vanilla_lint_base(key: tuple[str, int, int], base: dict) -> bytes:
    import zlib

    resolved, size, mtime_ns = key
    path_b = resolved.encode("utf-8")
    buf = bytearray(_VANILLA_LINT_MAGIC)
    buf += _VANILLA_LINT_HDR.pack(len(path_b), size, len(base["vehcs"]), mtime_ns)
    buf += path_b
    for idx, vsize, name, raw_uids in base["vehcs"]:
        name_b = name.encode("utf-8")
        buf += struct.pack("<IIIH", idx, vsize, len(raw_uids) // 8, len(name_b))
        buf += name_b
        buf += raw_uids
    contents = base["sound_contents"]
    buf += struct.pack("<II", len(contents), len(base["sound_cars"]))
    for c_map in contents:
        buf += struct.pack("<I", len(c_map))
        for obj_id, digest in c_map.items():
            buf += struct.pack("<I", obj_id)
            buf += digest
    for sid, idx, has_vsrt, c_idx in base["sound_cars"]:
        buf += struct.pack("<IIBi", sid, idx, 1 if has_vsrt else 0, c_idx)
    return zlib.compress(bytes(buf), level=1)


def _unpack_vanilla_lint_base(raw: bytes, expected_key: tuple[str, int, int]) -> dict | None:
    import zlib

    try:
        data = zlib.decompress(raw)
    except zlib.error:
        return None
    hdr_end = len(_VANILLA_LINT_MAGIC) + _VANILLA_LINT_HDR.size
    if len(data) < hdr_end or data[: len(_VANILLA_LINT_MAGIC)] != _VANILLA_LINT_MAGIC:
        return None
    path_len, size, n_vehcs, mtime_ns = _VANILLA_LINT_HDR.unpack_from(data, len(_VANILLA_LINT_MAGIC))
    pos = hdr_end
    resolved = data[pos : pos + path_len].decode("utf-8", "replace")
    pos += path_len
    if (resolved, size, mtime_ns) != expected_key:
        return None
    vehcs = []
    for _ in range(n_vehcs):
        idx, vsize, n_uids, name_len = struct.unpack_from("<IIIH", data, pos)
        pos += 14
        name = data[pos : pos + name_len].decode("utf-8", "replace")
        pos += name_len
        raw_uids = data[pos : pos + n_uids * 8]
        pos += n_uids * 8
        vehcs.append((idx, vsize, name, raw_uids))
    n_contents, n_cars = struct.unpack_from("<II", data, pos)
    pos += 8
    sound_contents: list[dict[int, bytes]] = []
    for _ in range(n_contents):
        (n_items,) = struct.unpack_from("<I", data, pos)
        pos += 4
        c_map: dict[int, bytes] = {}
        for _ in range(n_items):
            (obj_id,) = struct.unpack_from("<I", data, pos)
            pos += 4
            c_map[obj_id] = data[pos : pos + 20]
            pos += 20
        sound_contents.append(c_map)
    sound_cars = []
    for _ in range(n_cars):
        sid, idx, hv, c_idx = struct.unpack_from("<IIBi", data, pos)
        pos += 13
        sound_cars.append((sid, idx, bool(hv), c_idx))
    return {"vehcs": vehcs, "sound_contents": sound_contents, "sound_cars": sound_cars}


def _vanilla_lint_base(dsf: Path) -> dict:
    """Cached per-VEHC defined UIDs and per-car sound bank tables for the immutable vanilla archive."""
    from dsfforza.convert import engine_sound
    from dsfforza.formats import upvh
    from dsfforza.formats.vehicles import open_shallow

    resolved = os.path.normcase(str(dsf.resolve()))
    st = dsf.stat()
    key = (resolved, st.st_size, st.st_mtime_ns)
    hit = _VANILLA_LINT_MEMO.get(key)
    if hit is not None:
        return hit
    cache_file = _vanilla_lint_cache_path()
    if cache_file.is_file():
        with contextlib.suppress(OSError, struct.error, IndexError):
            parsed = _unpack_vanilla_lint_base(cache_file.read_bytes(), key)
            if parsed is not None:
                _VANILLA_LINT_MEMO[key] = parsed
                return parsed
    with dsf.open("rb") as stream:
        entries, ssic, _ = open_shallow(stream)
        for i, e in enumerate(entries):
            if e.tag == "SSIC":
                entries[i] = ssic
                break
        vehcs = []
        for idx, e in enumerate(entries):
            if e.tag != "VEHC":
                continue
            r, p = upvh.defined_by(stream, e)
            vehcs.append((idx, e.size, e.name or "?", b"".join(r | p)))
        sound = engine_sound._sound_records(stream, entries)
    content_id_map: dict[int, int] = {}
    sound_contents: list[dict[int, bytes]] = []
    sound_cars = []
    for sid, idx in sound["index"].items():
        c_map = sound["content"].get(sid)
        if c_map is None:
            c_idx = -1
        else:
            c_idx = content_id_map.get(id(c_map), -1)
            if c_idx < 0:
                c_idx = len(sound_contents)
                content_id_map[id(c_map)] = c_idx
                sound_contents.append(c_map)
        sound_cars.append((sid, idx, bool(sound["has_vsrt"].get(sid)), c_idx))
    base = {"vehcs": vehcs, "sound_contents": sound_contents, "sound_cars": sound_cars}
    _VANILLA_LINT_MEMO.clear()
    _VANILLA_LINT_MEMO[key] = base
    if cache_file.parent.is_dir():
        with contextlib.suppress(OSError):
            _fs.write_atomic(cache_file, _pack_vanilla_lint_base(key, base), keep_if_locked=True)
    return base


def _verify_vanilla_lint_base(base: dict, entries: list, out_sslp: list) -> dict[int, tuple[str, bytes]] | None:
    van_by_idx: dict[int, tuple[str, bytes]] = {}
    for idx, vsize, name, raw_uids in base["vehcs"]:
        if idx >= len(entries):
            return None
        e = entries[idx]
        if e.tag != "VEHC" or (e.name or "?") != name or e.size != vsize:
            return None
        van_by_idx[idx] = (name, raw_uids)
    out_kind0 = {sid: idx for sid, idx, kind in out_sslp if kind == 0}
    if any(out_kind0.get(sid) != idx for sid, idx, _, _ in base["sound_cars"]):
        return None
    return van_by_idx


def _build_lint_owners(stream, entries: list, van_by_idx: dict[int, tuple[str, bytes]]) -> dict:
    from dsfforza.formats import upvh

    owners: dict[bytes, list[tuple[int, str]]] = {}
    for idx, e in enumerate(entries):
        if e.tag != "VEHC":
            continue
        eid = id(e)
        van = van_by_idx.get(idx)
        if van is not None:
            name, raw_uids = van
            for off in range(0, len(raw_uids), 8):
                owners.setdefault(raw_uids[off : off + 8], []).append((eid, name))
        else:
            r, p = upvh.defined_by(stream, e)
            ename = e.name or "?"
            for u in r | p:
                owners.setdefault(u, []).append((eid, ename))
    return owners


def _build_lint_sound(stream, entries: list, out_sslp: list, base: dict) -> dict:
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.convert import engine_sound
    from dsfforza.formats import wwise_bank

    index_map: dict[int, int] = {}
    has_vsrt: dict[int, bool] = {}
    content: dict[int, dict[int, bytes]] = {}
    by_id: dict[int, set[int]] = {}
    van_sids: set[int] = set()
    for sid, idx, hv, c_idx in base["sound_cars"]:
        van_sids.add(sid)
        index_map[sid] = idx
        has_vsrt[sid] = hv
        if c_idx >= 0:
            c_map = base["sound_contents"][c_idx]
            content[sid] = c_map
            for obj_id in c_map:
                by_id.setdefault(obj_id, set()).add(sid)
    by_sha1: dict[bytes, dict[int, bytes]] = {}
    for sid, idx, kind in out_sslp:
        if kind != 0 or sid in van_sids:
            continue
        index_map[sid] = idx
        vsrt_ch = engine_sound._vsrt_children(stream, entries[idx])
        has_vsrt[sid] = vsrt_ch is not None
        if vsrt_ch is None:
            continue
        sbak_e = next((c for c in vsrt_ch if c.tag == "SBAK"), None)
        vsvh_e = next((c for c in vsrt_ch if c.tag == "VSVH"), None)
        if sbak_e is None or vsvh_e is None:
            continue
        raw_sbak = cv.read_leaf(stream, sbak_e)
        sig = hashlib.sha1(raw_sbak).digest()
        c_map = by_sha1.get(sig)
        if c_map is None:
            with contextlib.suppress(ValueError, KeyError, struct.error):
                c_map = engine_sound._content(wwise_bank.Bank.parse(raw_sbak), raw_sbak)
                by_sha1[sig] = c_map
        if c_map is not None:
            content[sid] = c_map
            for obj_id in c_map:
                by_id.setdefault(obj_id, set()).add(sid)
    return {"index": index_map, "has_vsrt": has_vsrt, "content": content, "by_id": by_id}


def _populate_lint_ctx_from_vanilla(ctx, stream, entries: list, dsf: Path) -> bool:
    """Seed `ctx._owners` and `ctx.sound` from the cached vanilla archive and scan only added
    cars, matching `upvh.uid_owners` and `engine_sound._sound_records` identically."""
    from dsfforza.build import clone_vehicle as cv

    if dsf is None or not dsf.is_file():
        return False
    try:
        base = _vanilla_lint_base(dsf)
    except (OSError, ValueError, StopIteration, KeyError, struct.error):
        return False
    out_sslp = cv.sslp_records(stream, entries)
    van_by_idx = _verify_vanilla_lint_base(base, entries, out_sslp)
    if van_by_idx is None:
        return False
    ctx._owners = _build_lint_owners(stream, entries, van_by_idx)
    ctx.sound = _build_lint_sound(stream, entries, out_sslp, base)
    return True


def _lint_in_process(
    out: Path,
    dsf: Path,
    cars: list[dict],
    log,
    *,
    facts: bool = False,
    defined: set[int] | frozenset = frozenset(),
) -> dict[str, dict]:
    from dsfforza.formats import upvh

    is_plan = Path(out).suffix == ".json"
    archive_path = None if is_plan else Path(out)
    plan_path = Path(out) if is_plan else None
    base_args = {
        "archive": archive_path,
        "plan": plan_path,
        "vanilla": dsf,
        "verbose": False,
        "no_sound": False,
        "allow_shared": False,
        "facts": facts,
        "command": "lint-many",
    }
    plain_glass_ids = {c["spool_id"] for c in cars if plain_glass(c)}
    defined_ids = {c["spool_id"] for c in cars if facts and c["spool_id"] in defined}
    found: dict[str, dict] = {}
    stream, entries, patches = upvh._open_lint_source(archive_path, plan_path)
    with contextlib.closing(stream):
        ctx = upvh.LintContext(stream, entries, dsf, patches=patches)
        try:
            _populate_lint_ctx_from_vanilla(ctx, stream, entries, dsf)
            for c in cars:
                _, row = upvh._lint_one_car(
                    ctx, f"{c['spool_id']}:{c['host']}", base_args, plain_glass_ids, defined_ids
                )
                c["lint"] = "ok" if row["ok"] else row["text"].strip()
                if "facts" in row:
                    found[c["media"]] = row["facts"]
                log(f"  lint {c['spool_id']} {c['media']}: {'ok' if c['lint'] == 'ok' else 'FAILED'}")
        finally:
            ctx.close()
    return found


def lint_all(
    out: Path,
    dsf: Path,
    cars: list[dict],
    parallel: int,
    log=print,
    *,
    facts: bool = False,
    defined: set[int] | frozenset = frozenset(),
) -> dict[str, dict]:
    """upvh lint for every car: up to `parallel` processes of `upvh lint-many`, each over
    a run of the cars (LINT_GROUP or more), so the archive and its cross-vehicle tables
    are read once per process instead of once per car (at hundreds of cars a single lint
    reads the whole archive for seconds). c["lint"] is "ok" or what `upvh lint --id`
    prints for the car. With `facts`: returns {media: upvh.lint_vehicle's facts} (with
    the defined UIDs of the `defined` spool IDs; src/dsfforza/build/pack_reuse.py). `out`: the merged archive,
    or its merge plan (MERGE_PLAN, a .json: lint-many --plan merges the cars in memory)."""

    import tempfile

    from dsfforza.build import jobpool

    if not cars:
        return {}
    if len(cars) <= LINT_IN_PROCESS_MAX or parallel <= 1:
        with jobpool.acquire("lint", LINT_RAM, log=log):
            return _lint_in_process(out, dsf, cars, log, facts=facts, defined=defined)
    flags = gentle.creation_flags(gentle.IDLE if os.name == "nt" else 0)
    # Build the cross-vehicle UID/sound tables once inside a single `upvh lint-many --jobs N`
    # process instead of repeating that scan per worker process; keep small batches at 1 worker
    # to avoid subprocess-pool spawn overhead.
    wanted = max(1, min(parallel, -(-len(cars) // 8))) if len(cars) > 8 else 1
    slots = jobpool.lease("lint", wanted, LINT_RAM, log=log, child=True)
    workers = len(slots)
    source = ["--plan", str(out)] if Path(out).suffix == ".json" else [str(out)]
    command = [
        sys.executable,
        "-m",
        "dsfforza.formats.upvh",
        "lint-many",
        *source,
        "--vanilla",
        str(dsf),
        "--jobs",
        str(workers),
    ]
    if facts:
        command += ["--facts"]
    spec_path: Path | None = None
    try:
        if len(cars) > 32:
            spec = {
                "cars": [f"{c['spool_id']}:{c['host']}" for c in cars],
                "plain_glass": [c["spool_id"] for c in cars if plain_glass(c)],
                "defined": [c["spool_id"] for c in cars if facts and c["spool_id"] in defined],
            }
            fd, raw_path = tempfile.mkstemp(prefix="dsff-lint-", suffix=".json")
            os.close(fd)
            spec_path = Path(raw_path)
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            command += ["--cars-file", str(spec_path)]
        else:
            for c in cars:
                command += ["--car", f"{c['spool_id']}:{c['host']}"]
                if plain_glass(c):
                    command += ["--plain-glass", str(c["spool_id"])]
                if facts and c["spool_id"] in defined:
                    command += ["--defined", str(c["spool_id"])]
        proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=flags
        )
        jobpool.adopt(slots[0], proc)
        return _lint_results([(cars, proc)], log)
    finally:
        if spec_path is not None:
            spec_path.unlink(missing_ok=True)
        for slot in slots:
            slot.release()


def _lint_results(procs: list, log) -> dict[str, dict]:
    """lint_all's results: c["lint"] for each car of each process, and the facts."""
    found: dict[str, dict] = {}
    for group, proc in procs:
        text, _ = proc.communicate()
        rows = {}
        for line in text.splitlines():
            if line.startswith("{"):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                rows[row.get("id")] = row
        for c in group:
            row = rows.get(c["spool_id"])
            if row is None:  # the process died before this car
                c["lint"] = f"lint did not run (upvh lint-many exit code {proc.returncode}): {text.strip()[-1500:]}"
            else:
                c["lint"] = "ok" if row["ok"] else row["text"].strip()
                if "facts" in row:
                    found[c["media"]] = row["facts"]
            log(f"  lint {c['spool_id']} {c['media']}: {'ok' if c['lint'] == 'ok' else 'FAILED'}")
    return found
