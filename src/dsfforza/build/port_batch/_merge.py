"""Merge vehicle chunks and register their clones in the vanilla archive."""

from __future__ import annotations

import bisect
import struct
import sys
from pathlib import Path

from dsfforza.build.pack_reuse import MERGE_PLAN
from dsfforza.build.port_batch.runtime import game_from_dsf
from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY_LIMIT


class MultiStream:
    """Several files read as one address space: the vanilla archive at 0 and each
    car's chunk file after it, so chnk.write_chunk can copy from all of them."""

    def __init__(self, first: Path):
        self.parts: list[tuple[int, int, object]] = []
        self.starts: list[int] = []  # each part's start, ascending (bisect: a merge reads millions of leaves)
        self._mmaps: list[object | None] = []
        self._mvs: list[memoryview | None] = []
        self._mmap_failed: list[bool] = []
        self._last_k = -1
        self._last_start = 0
        self._last_end = 0
        self.size = 0
        self.pos = 0
        self.add(first)

    def add(self, path: Path) -> int:
        """Append a file to the address space, at the next 4 KiB boundary; returns where it
        starts."""
        handle = path.open("rb")
        size = path.stat().st_size
        base = self.size
        self.parts.append((base, base + size, handle))
        self.starts.append(base)
        self._mmaps.append(None)
        self._mvs.append(None)
        self._mmap_failed.append(False)
        self.size += -(-size // 0x1000) * 0x1000
        return base

    def seek(self, pos: int, whence: int = 0) -> int:
        self.pos = pos if whence == 0 else self.pos + pos if whence == 1 else self.size + pos
        return self.pos

    def tell(self) -> int:
        return self.pos

    def _ensure_part_view(self, k: int) -> memoryview | None:
        mv = self._mvs[k]
        if mv is not None:
            return mv
        if sys.platform == "emscripten" or self._mmap_failed[k]:
            return None
        import mmap

        _, _, handle = self.parts[k]
        try:
            saved = handle.tell()
            mm = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            # On Windows, mmap.mmap(fd, 0) resets the OS file pointer to 0 without invalidating
            # BufferedReader's internal buffer; flush the buffer and restore the exact position.
            handle.seek(0, 2)
            handle.seek(saved)
            mv = memoryview(mm)
        except (OSError, ValueError):
            self._mmap_failed[k] = True
            return None
        self._mmaps[k] = mm
        self._mvs[k] = mv
        return mv

    def view_part(self, pos: int) -> tuple[memoryview, int] | None:
        """Return a cached read-only `(memoryview, part_start)` for the file containing `pos`, or None."""
        if sys.platform == "emscripten":
            return None
        if self._last_k >= 0 and self._last_start <= pos < self._last_end:
            mv = self._ensure_part_view(self._last_k)
            return (mv, self._last_start) if mv is not None else None
        k = bisect.bisect_right(self.starts, pos) - 1
        if k < 0:
            return None
        start, end, _ = self.parts[k]
        if not start <= pos < end:
            return None
        self._last_k, self._last_start, self._last_end = k, start, end
        mv = self._ensure_part_view(k)
        return (mv, start) if mv is not None else None

    def read_slice(self, pos: int, n: int) -> bytes:
        """Read `n` bytes starting at `pos` without mutating `self.pos`, using cached mmap slices on desktop."""
        if n <= 0:
            return b""
        if self._last_k >= 0 and self._last_start <= pos < self._last_end:
            k = self._last_k
            start, end, handle = self.parts[k]
        else:
            k = bisect.bisect_right(self.starts, pos) - 1
            if k < 0:
                return b""
            start, end, handle = self.parts[k]
            if not pos < end:
                return b""
            self._last_k, self._last_start, self._last_end = k, start, end
        avail = min(n, end - pos)
        mv = self._ensure_part_view(k)
        if mv is not None:
            off = pos - start
            return bytes(mv[off : off + avail])
        handle.seek(pos - start)
        return handle.read(avail)

    def read(self, n: int = -1) -> bytes:
        """Up to n bytes from the current position, within the file it falls in (b"" between
        files and past the end)."""
        k = bisect.bisect_right(self.starts, self.pos) - 1
        if k < 0:
            return b""
        start, end, handle = self.parts[k]
        if not self.pos < end:
            return b""
        if n < 0:
            n = end - self.pos
        avail = min(n, end - self.pos)
        mv = self._ensure_part_view(k)
        if mv is not None:
            off = self.pos - start
            data = bytes(mv[off : off + avail])
            self.pos += len(data)
            return data
        handle.seek(self.pos - start)
        data = handle.read(avail)
        self.pos += len(data)
        return data

    def mapped_part(self, pos: int):
        """Return (mmap, part_start) for the file containing ``pos``, or None."""
        import mmap

        # Under Emscripten/Pyodide, mmap copies the entire file into the wasm heap on every call.
        if sys.platform == "emscripten":
            return None
        k = bisect.bisect_right(self.starts, pos) - 1
        if k < 0:
            return None
        start, end, handle = self.parts[k]
        if not start <= pos < end:
            return None
        try:
            saved = handle.tell()
            mm = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            # On Windows, mmap.mmap(fd, 0) resets the OS file pointer to 0 without invalidating
            # BufferedReader's internal buffer; flush the buffer and restore the exact position.
            handle.seek(0, 2)
            handle.seek(saved)
        except (OSError, ValueError):
            return None
        return mm, start

    def close(self) -> None:
        for mv in self._mvs:
            if mv is not None:
                mv.release()
        self._mvs.clear()
        for mm in self._mmaps:
            if mm is not None:
                mm.close()
        self._mmaps.clear()
        self._mmap_failed.clear()
        for _, _, handle in self.parts:
            handle.close()


def _unpack_clash(val) -> tuple[str, list[str]]:
    if isinstance(val, tuple):
        return val[0], list(val[1])
    return "UID clash", list(val)


def merge(
    dsf: Path,
    out: Path,
    results: list[dict],
    work: Path,
    log=print,
    root_limit: int = ENTRY_LIMIT,
    *,
    write: bool = True,
    info: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """Register every built car into a copy of the vanilla archive. Returns (entries
    of the manifest's "cars", failures found here). Cars that define a resource or
    MODL part UID or a Forza Wwise sound ID another vehicle defines too are left out
    (cause "UID clash" or "Wwise ID clash") and the rest are registered again, so one
    clash doesn't fail the whole batch. `write` and `info`: as register_cars (the
    archive is written only when it fits in a CHNK)."""
    failed: list[dict] = []
    while True:
        cars, found, clashing = register_cars(dsf, out, results, work, log, root_limit, write=write, info=info)
        failed += found
        if not clashing:
            return cars, failed
        log(f"UID/Wwise ID clashes in {sorted(clashing)}; merging again without them (rebuild those cars)")
        for r in results:
            if r["media"] not in clashing:
                continue
            cause, ids = _unpack_clash(clashing[r["media"]])
            kind = "Wwise IDs" if cause == "Wwise ID clash" else "UIDs"
            failed.append(
                {
                    **r,
                    "ok": False,
                    "cause": cause,
                    "error": f"defines {kind} another vehicle defines too: {', '.join(ids[:4])}",
                }
            )
        left_out = {f["media"] for f in failed}
        results = [r for r in results if r["media"] not in left_out]
        if not results:
            return [], failed


def register_cars(
    dsf: Path,
    out: Path,
    results: list[dict],
    work: Path,
    log=print,
    root_limit: int = ENTRY_LIMIT,
    *,
    write: bool = True,
    info: dict | None = None,
) -> tuple[list[dict], list[dict], dict[str, list[str]]]:
    """One merge pass: (manifest "cars", failures, {media: clashing UIDs}). The
    archive is written only when no car clashes, `write` is set and it fits in one CHNK
    (chnk.SIZE_LIMIT: its sizes and offsets are u32); otherwise `out` is removed (an
    earlier build's would not match). `info` (a dict) gets "written" (whether it was),
    "total" (the archive's size as laid out) and "plan" (merged_view's cars: what the
    registered cars were merged from, in order)."""
    from dsfforza.build import car_manager, clone_vehicle, port_car
    from dsfforza.formats.chnk import parse_entry, read_chunk
    from dsfforza.formats.vehicles import open_shallow

    stream = MultiStream(dsf)
    failed = []
    plan = []
    try:
        entries, ssic, orig_records = open_shallow(stream)
        for i, e in enumerate(entries):
            if e.tag == "SSIC":
                entries[i] = ssic
                break
        cars = []
        all_clones = []
        car_specs = []
        for r in sorted(results, key=lambda r: r.get("new_id", r["spool_id"])):
            chunk_path = work / f"{r['media']}.chnk"
            if not chunk_path.exists():
                failed.append({**r, "ok": False, "cause": "merge", "error": f"{chunk_path.name} missing"})
                continue
            base = stream.add(chunk_path)
            try:
                clones = read_chunk(stream, base, depth=0).entries
            except (ValueError, struct.error) as error:
                failed.append({**r, "ok": False, "cause": "merge", "error": f"{chunk_path.name}: {error}"})
                continue
            if len(clones) != 3 or any(c.tag != "VEHC" for c in clones):
                failed.append({**r, "ok": False, "cause": "merge", "error": "car chunk is not three VEHC entries"})
                continue
            new_id = r.get("new_id", r["spool_id"])
            chunk_id = r["spool_id"]  # the ID the car's chunk holds
            if new_id != r["spool_id"]:
                # The ID lives only in VSVH, VO3D, SPID and UPVH of the full entry (clone_vehicle).
                clones[0] = parse_entry(stream, clones[0])
                clone_vehicle.patch_ids(stream, clones[0], r["spool_id"], new_id)
                r = {
                    **r,
                    "spool_id": new_id,
                    "entry": {
                        **r["entry"],
                        "spool_id": new_id,
                        "interior_id": new_id + 1000,
                        "exterior_id": new_id + 2000,
                    },
                }
            if len(entries) + len(all_clones) + 3 > root_limit:
                failed.append(
                    {
                        **r,
                        "ok": False,
                        "cause": "root entry limit",
                        "error": f"{len(entries) + len(all_clones)} root entries; the limit is {root_limit} (--root-limit)",
                    }
                )
                continue
            vsct_d = (r.get("entry") or {}).get("vsct")
            vsct_spec = port_car.vsct_spec_from_dict(vsct_d)
            all_clones.extend(clones)
            car_specs.append((r["host"], r["spool_id"], len(clones), vsct_spec))
            cars.append(r["entry"])
            plan.append(
                {
                    "chunk": str(chunk_path),
                    "chunk_id": chunk_id,
                    "spool_id": r["spool_id"],
                    "host": r["host"],
                    **({"vsct": vsct_d} if isinstance(vsct_d, dict) else {}),
                }
            )
        if all_clones:
            _register_clones_bulk(stream, entries, ssic, orig_records, all_clones, car_specs)
        records = {s: i for s, i, _ in clone_vehicle.sslp_records(stream, entries)}
        for c in cars:
            c["vehc"] = [records[c["spool_id"] + k] for k in clone_vehicle.KIND_OFFSETS]
        clashes = port_car.uid_clashes(
            stream,
            entries,
            {i for c in cars for i in c["vehc"]},
            base_uids=car_manager.archive_uids(dsf),
        )
        if clashes:
            return (
                cars,
                failed,
                {
                    c["media"]: sorted({u for i in c["vehc"] for u in clashes.get(i, [])})
                    for c in cars
                    if any(i in clashes for i in c["vehc"])
                },
            )
        sclashes = port_car.sound_clashes(
            stream,
            entries,
            {c["vehc"][0] for c in cars},
            reserved=car_manager.archive_sound_ids(dsf, game=game_from_dsf(dsf)),
        )
        if sclashes:
            return (
                cars,
                failed,
                {c["media"]: ("Wwise ID clash", sclashes[c["vehc"][0]]) for c in cars if c["vehc"][0] in sclashes},
            )
        write_merged(out, stream, entries, len(cars), log, write=write, info=info, plan=plan)
    finally:
        stream.close()
    return cars, failed, {}


def write_merged(out: Path, stream, entries: list, count: int, log=print, *, write: bool, info, plan: list) -> None:
    """register_cars' last step: write the merged archive when `write` is set and it fits in one
    CHNK, else remove `out` and say why (see register_cars)."""
    from dsfforza.formats.chnk import SIZE_LIMIT, layout, write_chunk

    memo: dict = {}
    total = layout(entries, memo)[0]
    if info is not None:
        info.update(written=False, total=total, plan=plan)
    if not write or total > SIZE_LIMIT:
        out.unlink(missing_ok=True)  # an earlier build's archive doesn't hold these cars
        why = (
            "--no-archive"
            if total <= SIZE_LIMIT
            else f"{count} cars make it {total / 2**30:.2f} GiB, and a CHNK's sizes and offsets are u32 (at most 4 GiB)"
        )
        log(
            f"note: {out.name} not written ({why}). The car packages don't need it: lint reads the cars "
            f"merged in memory ({MERGE_PLAN}), the garage pictures render from smaller archives ({SHARDS}/)"
        )
        return
    version = vehicle_spool.output_version(entries, memo, merged=True)
    if version == vehicle_spool.EXTENDED_VERSION:
        log(vehicle_spool.STAGING_NOTICE)
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(out.name + ".tmp")
    try:
        with temp.open("wb") as handle:
            write_chunk(handle, stream, entries, version, memo)
        Path(temp).replace(out)
    finally:
        temp.unlink(missing_ok=True)  # a failed write leaves no 1-2 GB partial copy behind
    if info is not None:
        info["written"] = True
    size = out.stat().st_size
    if size >= 1 << 31:
        # The vanilla file layer clamps seek positions of 2 GiB and up to 0 (spool-limits.md).
        log(
            f"note: {out.name} is {size / 2**30:.2f} GiB; past 2 GiB it needs dsfcars.asi "
            f"[archive] large_files=1 (the default)"
        )


SHARDS = "shards"  # <build>/shards/: the garage renders' archives then (removed after the GUI step)


def _register_clones_bulk(stream, entries: list, ssic, records: list, all_clones: list, car_specs: list) -> None:
    """Insert `all_clones` after the last VEHC and rebuild SSLP and VSCT in one O(N) pass."""
    from dsfforza.build.clone_vehicle import KIND_OFFSETS, build_vsct_records, read_leaf
    from dsfforza.convert import lamp_shaders
    from dsfforza.formats.vehicles import SSLP_RECORD, VSCT_RECORD, find

    if ssic.children is not None and find(ssic.children, "MDXN", None) is not None:
        lamp_shaders.inject_ssic_gpchs(stream, ssic)
    nonr = find(ssic.children, "NONR")
    sslp_entry = find(nonr.children, "SSLP")
    vsct_entry = find(nonr.children, "VSCT")
    sslp_data = read_leaf(stream, sslp_entry)
    vsct_data = read_leaf(stream, vsct_entry)

    insert_at = max(i for i, e in enumerate(entries) if e.tag == "VEHC") + 1
    total_added = len(all_clones)
    entries[insert_at:insert_at] = all_clones

    header = bytearray(sslp_data[:0x1C])
    count = struct.unpack_from("<H", header, 2)[0]
    struct.pack_into("<H", header, 2, count + total_added)
    body = bytearray()
    for sid, index, kind in records:
        body += SSLP_RECORD.pack(sid, index + total_added if index >= insert_at else index, kind)
    cur = insert_at
    for spec in car_specs:
        _host, new_id, n_clones = spec[0], spec[1], spec[2]
        for k in range(min(3, n_clones)):
            body += SSLP_RECORD.pack(new_id + KIND_OFFSETS[k], cur + k, k)
        cur += n_clones
    sslp_entry.payload = bytes(header + body)

    version, vsct_count = struct.unpack_from("<HH", vsct_data, 4)
    by_source: dict[int, list[bytes]] = {}
    for i in range(vsct_count):
        rec = vsct_data[8 + i * VSCT_RECORD.size : 8 + (i + 1) * VSCT_RECORD.size]
        by_source.setdefault(struct.unpack_from("<H", rec, 0)[0], []).append(rec)
    added_vsct = bytearray()
    for spec in car_specs:
        source_id, new_id = spec[0], spec[1]
        vsct_spec = spec[3] if len(spec) > 3 else None
        if vsct_spec is not None:
            added_vsct += build_vsct_records(new_id, vsct_spec)
            continue
        src_recs = by_source.get(source_id, [])
        if len(src_recs) != 3:
            raise ValueError(f"expected 3 VSCT records for {source_id}, found {len(src_recs)}")
        new_hdr = struct.pack("<H", new_id)
        for rec in src_recs:
            added_vsct += new_hdr + rec[2:]
    vsct_entry.payload = (
        vsct_data[:4] + struct.pack("<HH", version, vsct_count + 3 * len(car_specs)) + vsct_data[8:] + bytes(added_vsct)
    )


def merged_view_shallow(dsf: Path, plan: list[dict]) -> tuple[MultiStream, list, dict[int, tuple[int, int]]]:
    """Like `merged_view`, but keeps every vanilla and ported VEHC entry shallow (`depth=0`,
    `children=None`) and registers all cars into SSLP/VSCT in one O(N) pass. Returns
    `(stream, entries, patches)` where `patches` maps `id(kind0_vehc)` -> `(chunk_id, spool_id)`
    for cars whose chunk ID differs from their assigned spool ID."""
    from dsfforza.build import port_car
    from dsfforza.formats.chnk import read_chunk
    from dsfforza.formats.vehicles import open_shallow

    stream = MultiStream(dsf)
    try:
        entries, ssic, records = open_shallow(stream)
        for i, e in enumerate(entries):
            if e.tag == "SSIC":
                entries[i] = ssic
                break
        all_clones: list = []
        car_specs: list = []
        patches: dict[int, tuple[int, int]] = {}
        for car in plan:
            base = stream.add(Path(car["chunk"]))
            clones = read_chunk(stream, base, depth=0).entries
            if car["chunk_id"] != car["spool_id"]:
                patches[id(clones[0])] = (car["chunk_id"], car["spool_id"])
            all_clones.extend(clones)
            car_specs.append((car["host"], car["spool_id"], len(clones), port_car.vsct_spec_from_dict(car.get("vsct"))))
        _register_clones_bulk(stream, entries, ssic, records, all_clones, car_specs)
    except BaseException:
        stream.close()
        raise
    return stream, entries, patches


def merged_view(dsf: Path, plan: list[dict]) -> tuple[MultiStream, list]:
    """(stream, root entries) of the merged archive as register_cars lays it out, in
    memory: the vanilla archive and each car of `plan` (register_cars' info["plan"]:
    its chunk file, the ID the chunk holds, its spool ID and host) registered in that
    order, as register_cars registers them. Readers that go through
    clone_vehicle.read_leaf or vehicle_mesh.payload (upvh lint) see what the archive
    would hold; nothing is written, so there is no size limit. The caller closes the
    stream."""
    from dsfforza.build import clone_vehicle, port_car
    from dsfforza.formats.chnk import read_chunk

    stream = MultiStream(dsf)
    try:
        entries = read_chunk(stream, 0).entries
        for car in plan:
            base = stream.add(Path(car["chunk"]))
            clones = read_chunk(stream, base).entries
            if car["chunk_id"] != car["spool_id"]:
                clone_vehicle.patch_ids(stream, clones[0], car["chunk_id"], car["spool_id"])
            clone_vehicle.register_clones(
                stream,
                entries,
                clones,
                car["host"],
                car["spool_id"],
                vsct=port_car.vsct_spec_from_dict(car.get("vsct")),
            )
    except BaseException:
        stream.close()
        raise
    return stream, entries
