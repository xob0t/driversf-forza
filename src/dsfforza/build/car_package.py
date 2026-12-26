"""Per-car packages for dsfcars.asi's [archive] packages (experimental; research/car-packages.md).

    uv run dsff car_package make --chnk out/build/work/BMW_M3E30_91.chnk --id 700 \\
        --host 205 --out out/cp/game/dsfcars/cars/BMW_M3E30_91.sp --list out/cp/game/dsfcars/cars/cars.txt
    uv run dsff car_package show out/cp/game/dsfcars/cars/BMW_M3E30_91.sp
    uv run dsff car_package pack --build out/build --media BMW_M3E30_91 --out out/packages
    uv run dsff car_package validate out/packages/forza.fh1.BMW_M3E30_91.dsfcar

The distributed form (.dsfcar, a zip with this .sp, its manifest and its images) is
src/dsfforza/build/dsfcar.py.

A package is a CHNK of four root entries: the car's three VEHC entries (kinds 0, 1, 2:
the full car, the interior, the clean exterior; port_batch's work/<media>.chnk) and a VSCT
entry with the car's three VSCT records (the host's, as clone_vehicle.register_clones
makes them). The full VEHC holds a model ID in four fields (VSVH, VO3D, SPID, UPVH:
clone_vehicle.ID_FIELDS): the builder's in a distributed package, which the car manager
installs as it is. dsfcars.asi writes the listed ID (the list file's "id path" line) into
those fields of the data it serves, and into the SSLP and VSCT records it adds
(research/car-packages.md, "Model ID in memory").
"""

from __future__ import annotations

import argparse
import io
import json
import struct
import sys
from pathlib import Path

from dsfforza.build import _fs, car_compression, dsfcar
from dsfforza.build.clone_vehicle import (
    ID_FIELDS,
    VsctSpec,
    build_vsct_records,
    patch_ids,
    patch_vsct_ids,
    read_leaf,
)
from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY, FILL, HEADER, MAGIC, Entry, read_chunk, walk, write_chunk
from dsfforza.formats.vehicles import VSCT_RECORD, find

KINDS = 3
_VSCT_CACHE: dict[tuple[str, int, int], dict[int, bytes]] = {}


def car_id(stream, vehc: Entry) -> int:
    """The model ID the full VEHC holds (its VO3D's first u32, clone_vehicle.ID_FIELDS)."""
    return _model_id(stream, vehc.children or [])


def _model_id(stream, entries: list[Entry]) -> int:
    for _, entry in walk(entries):
        if entry.tag == "VO3D" and entry.children is None:
            return struct.unpack_from("<I", read_leaf(stream, entry), ID_FIELDS["VO3D"])[0]
    raise ValueError("no VO3D in the full VEHC")


def id_fields(stream, vehc: Entry) -> list[tuple[str, int]]:
    """(tag, value) of every model-ID field in a VEHC (clone_vehicle.ID_FIELDS), in tree
    order: what dsfcars.asi's pkg_set_ids writes the listed ID into."""
    out = []
    for _, entry in walk(vehc.children or []):
        at = ID_FIELDS.get(entry.tag)
        if at is not None and entry.children is None and at + 4 <= entry.size:
            out.append((entry.tag, struct.unpack_from("<I", read_leaf(stream, entry), at)[0]))
    return out


def host_vsct_map(archive: Path) -> dict[int, bytes]:
    """{host_id: concatenated 3 VSCT records} for every host in ``archive``, cached by file stat."""
    st = archive.stat()
    key = (str(archive.resolve()), st.st_size, st.st_mtime_ns)
    cached = _VSCT_CACHE.get(key)
    if cached is not None:
        return cached
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0, depth=2)
        vsct = find(find(find(root.entries, "SSIC").children, "NONR").children, "VSCT")
        data = read_leaf(stream, vsct)
    count = struct.unpack_from("<H", data, 6)[0]
    size = VSCT_RECORD.size
    grouped: dict[int, list[bytes]] = {}
    for i in range(count):
        rec = data[8 + i * size : 8 + (i + 1) * size]
        hid = struct.unpack_from("<H", rec)[0]
        grouped.setdefault(hid, []).append(rec)
    out = {hid: b"".join(recs) for hid, recs in grouped.items() if len(recs) == KINDS}
    if len(_VSCT_CACHE) >= 4:
        _VSCT_CACHE.clear()
    _VSCT_CACHE[key] = out
    return out


def host_vsct(archive: Path, host: int) -> bytes:
    """The three VSCT records of host in the vanilla archive."""
    table = host_vsct_map(archive)
    if host in table:
        return table[host]
    # Preserve exact error count for diagnostic messages when host has != KINDS records.
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0, depth=2)
        vsct = find(find(find(root.entries, "SSIC").children, "NONR").children, "VSCT")
        data = read_leaf(stream, vsct)
    count = struct.unpack_from("<H", data, 6)[0]
    size = VSCT_RECORD.size
    mine = [
        data[8 + i * size : 8 + (i + 1) * size]
        for i in range(count)
        if struct.unpack_from("<H", data, 8 + i * size)[0] == host
    ]
    raise ValueError(f"expected {KINDS} VSCT records for host {host}, found {len(mine)}")


def _read_vo3d_id_fast(mv: memoryview, vehc_off: int, vehc_size: int) -> int | None:
    """Locate VEHC 0 -> NONR -> VO3D in `mv` using direct struct unpack (returns None on fallback)."""
    end = vehc_off + vehc_size
    if vehc_off < 0 or end > len(mv) or vehc_size < HEADER.size:
        return None
    magic, _, count, raw_ver = HEADER.unpack_from(mv, vehc_off)
    if magic != MAGIC or (raw_ver & 0x80000000) or vehc_off + HEADER.size + count * ENTRY.size > end:
        return None
    for i in range(count):
        tag_b, off, _ver, _nlen, _al, _res, size = ENTRY.unpack_from(mv, vehc_off + HEADER.size + i * ENTRY.size)
        if tag_b != b"NONR":
            continue
        n_off = vehc_off + off
        n_end = n_off + size
        if n_off < vehc_off or n_end > end or size < HEADER.size:
            return None
        n_magic, _, n_count, n_ver = HEADER.unpack_from(mv, n_off)
        if n_magic != MAGIC or (n_ver & 0x80000000) or n_off + HEADER.size + n_count * ENTRY.size > n_end:
            return None
        for j in range(n_count):
            ctag, coff, _cv, _cnl, _cal, _cres, csize = ENTRY.unpack_from(mv, n_off + HEADER.size + j * ENTRY.size)
            if ctag == b"VO3D":
                v_off = n_off + coff + ID_FIELDS["VO3D"]
                if csize >= ID_FIELDS["VO3D"] + 4 and v_off + 4 <= n_end:
                    return struct.unpack_from("<I", mv, v_off)[0]
                return None
        # Match reference car_id(): only inspect the first NONR container.
        return None
    return None


def _parse_raw_vehc_specs(
    raw: bytes, mv: memoryview, chnk: Path
) -> tuple[list[tuple[bytes, int, int, int, int, bytes, int]], int] | None:
    """Validate and unpack the 3 top-level VEHC entries of `chnk`, returning `(specs, peak_read_size)`."""
    n_raw = len(raw)
    if n_raw < HEADER.size + KINDS * ENTRY.size:
        return None
    magic, _, count, raw_ver = HEADER.unpack_from(mv, 0)
    if magic != MAGIC or (raw_ver & 0x80000000) or count != KINDS:
        return None
    specs: list[tuple[bytes, int, int, int, int, bytes, int]] = []
    peak = 0
    for i in range(KINDS):
        tag_b, off, ver, nlen, align_log2, reserved, size = ENTRY.unpack_from(mv, HEADER.size + i * ENTRY.size)
        if tag_b != b"VEHC":
            raise ValueError(f"{chnk} is not three VEHC entries")
        if size < HEADER.size:
            raise ValueError(f"{chnk}: VEHC {i} is smaller than a CHNK header ({size} bytes)")
        name_end = off + size + nlen
        if nlen > 252 or not 0 <= align_log2 <= 31 or name_end > n_raw:
            return None
        name_raw = raw[off + size : name_end] if nlen else b""
        # Exact match for vehicle_spool.read_size(entry, size):
        name_pad = (nlen + 3) & ~3
        align = 1 << align_log2
        if align > vehicle_spool.PLUGIN_READ_BUFFER:
            raise ValueError(
                f"{chnk}: VEHC {i} alignment {align:#x} exceeds plugin buffer {vehicle_spool.PLUGIN_READ_BUFFER:#x}"
            )
        span = (size + name_pad + align - 1) & -align
        peak = max(peak, (span + vehicle_spool.SECTOR - 1) & -vehicle_spool.SECTOR)
        specs.append((tag_b, off, ver, align_log2, reserved, name_raw, size))
    return specs, peak


def _layout_raw_parts(parts: list[tuple[bytes, int, int, int, int, bytes, int]]) -> tuple[int, list[int]]:
    """Exact offset layout matching `chnk.layout` for top-level raw entries."""
    position = HEADER.size + ENTRY.size * len(parts)
    offsets: list[int] = []
    largest = 0
    for _tag, _off, _ver, align_log2, _res, name_raw, size in parts:
        largest = max(largest, align_log2)
        mask = (1 << align_log2) - 1
        if mask:
            position = (position + mask) & ~mask
        offsets.append(position)
        position = (position + ((size + 3) & ~3) + len(name_raw) + mask) & ~mask
    if largest:
        lmask = (1 << largest) - 1
        position = (position + lmask) & ~lmask
    return position, offsets


def _make_bytes_fast(
    chnk: Path,
    vsct_or_spec: bytes | VsctSpec,
    *,
    patch_override_id: bool = False,
    as_bytearray: bool = False,
    raw_sha256_out: list[str] | None = None,
) -> tuple[int, bytes | bytearray] | None:
    """Zero-copy single-allocation fast path for `make_bytes(chnk, None, host, archive)`.

    Reads `chnk` once, slices the three VEHC payloads directly into a pre-allocated output
    CHNK buffer alongside the VSCT entry, producing output byte-for-byte identical to `write_chunk`."""
    raw = chnk.read_bytes()
    mv = memoryview(raw)
    try:
        parsed = _parse_raw_vehc_specs(raw, mv, chnk)
        if parsed is None:
            return None
        specs, peak = parsed
        old_id = _read_vo3d_id_fast(mv, specs[0][1], specs[0][6])
        if old_id is None:
            return None
        if isinstance(vsct_or_spec, VsctSpec):
            vsct = build_vsct_records(old_id, vsct_or_spec)
        elif patch_override_id:
            vsct = patch_vsct_ids(vsct_or_spec, old_id)
        else:
            vsct = vsct_or_spec
        all_parts = [*specs, (b"VSCT", 0, 0, 4, 0, b"", len(vsct))]
        version = vehicle_spool.root_version(peak)
        total, dst_offsets = _layout_raw_parts(all_parts)
        if total > 0xFFFFFFFF or any(off > 0xFFFFFFFF for off in dst_offsets):
            return None
        buf = bytearray(total)
        HEADER.pack_into(buf, 0, MAGIC, total, len(all_parts), version)
        out_mv = memoryview(buf)
        try:
            cur_pos = HEADER.size + ENTRY.size * len(all_parts)
            for idx, ((tag_b, src_off, ver, align_log2, reserved, name_raw, size), dst_off) in enumerate(
                zip(all_parts, dst_offsets, strict=True)
            ):
                ENTRY.pack_into(
                    buf, HEADER.size + idx * ENTRY.size, tag_b, dst_off, ver, len(name_raw), align_log2, reserved, size
                )
                if dst_off > cur_pos:
                    out_mv[cur_pos:dst_off] = FILL * (dst_off - cur_pos)
                if idx < KINDS:
                    out_mv[dst_off : dst_off + size] = mv[src_off : src_off + size]
                    if name_raw:
                        out_mv[dst_off + size : dst_off + size + len(name_raw)] = name_raw
                    cur_pos = dst_off + size + len(name_raw)
                else:
                    out_mv[dst_off : dst_off + len(vsct)] = vsct
                    cur_pos = dst_off + len(vsct)
            if total > cur_pos:
                out_mv[cur_pos:total] = FILL * (total - cur_pos)
        finally:
            out_mv.release()
    finally:
        mv.release()
    if raw_sha256_out is not None:
        raw_sha256_out.append(dsfcar.sha256(raw))
    return old_id, (buf if as_bytearray else bytes(buf))


def _check_vehc_entries(chnk: Path, entries: list[Entry]) -> None:
    """Reject empty or structurally invalid VEHC entries before computing or allocating layout."""
    for idx, entry in enumerate(entries):
        if entry.size < HEADER.size:
            raise ValueError(f"{chnk}: VEHC {idx} is smaller than a CHNK header ({entry.size} bytes)")
        if not 0 <= entry.align_log2 <= 31 or (1 << entry.align_log2) > vehicle_spool.PLUGIN_READ_BUFFER:
            raise ValueError(
                f"{chnk}: VEHC {idx} alignment {1 << entry.align_log2:#x} exceeds plugin buffer "
                f"{vehicle_spool.PLUGIN_READ_BUFFER:#x}"
            )


def _validate_vsct_override(vsct_override: VsctSpec | bytes) -> VsctSpec | bytes:
    """Validate `vsct_override` type and length before any file IO."""
    if isinstance(vsct_override, VsctSpec):
        return vsct_override
    if isinstance(vsct_override, (bytes, bytearray, memoryview)):
        raw_vsct = bytes(vsct_override)
        if len(raw_vsct) != KINDS * VSCT_RECORD.size:
            raise ValueError(f"expected {KINDS * VSCT_RECORD.size} bytes (3 VSCT records), got {len(raw_vsct)}")
        return raw_vsct
    raise TypeError(f"vsct_override must be VsctSpec, 84-byte bytes-like, or None; got {type(vsct_override).__name__}")


def _resolve_vsct_override(vsct_override: VsctSpec | bytes, spool_id: int) -> bytes:
    """Resolve a validated VsctSpec or 84-byte VSCT payload for `spool_id`."""
    if isinstance(vsct_override, VsctSpec):
        return build_vsct_records(spool_id, vsct_override)
    return patch_vsct_ids(vsct_override, spool_id)


def make_bytes(
    chnk: Path,
    new_id: int | None,
    host: int | None = None,
    archive: Path | None = None,
    *,
    as_bytearray: bool = False,
    raw_sha256_out: list[str] | None = None,
    vsct_override: VsctSpec | bytes | None = None,
) -> tuple[int, bytes | bytearray]:
    """Build the package .sp bytes in memory; returns (old_id, sp_bytes).

    When `vsct_override` (a VsctSpec or 84-byte triple of VSCT records) is provided,
    the package's VSCT entry is built from it directly without reading `archive`, and
    its 3 record IDs are written to `new_id` (or `old_id` when `new_id is None`)."""
    if new_id is not None and not 1 <= new_id <= 999:
        raise ValueError("a base model ID is 1..999 (the LOD request adds 1000 and 2000)")
    vsct_fast: bytes | VsctSpec
    if vsct_override is not None:
        validated = _validate_vsct_override(vsct_override)
        vsct_fast = _resolve_vsct_override(validated, new_id) if new_id is not None else validated
    else:
        if host is None or archive is None:
            raise ValueError("host and archive are required when vsct_override is None")
        vsct_fast = host_vsct(archive, host)
    if new_id is None:
        fast = _make_bytes_fast(
            chnk,
            vsct_fast,
            patch_override_id=vsct_override is not None,
            as_bytearray=as_bytearray,
            raw_sha256_out=raw_sha256_out,
        )
        if fast is not None:
            return fast
    with chnk.open("rb") as stream:
        if new_id is None:
            # Fallback when chunk is compressed or non-standard: read root at depth=0 so VEHC blobs copy raw.
            root = read_chunk(stream, 0, depth=0)
            entries = root.entries
            if len(entries) != KINDS or any(e.tag != "VEHC" for e in entries):
                raise ValueError(f"{chnk} is not three VEHC entries")
            _check_vehc_entries(chnk, entries)
            vehc0 = read_chunk(stream, entries[0].offset, depth=2)
            nonr = find(vehc0.entries, "NONR")
            vo3d = find(nonr.children or [], "VO3D")
            old_id = struct.unpack_from("<I", read_leaf(stream, vo3d), ID_FIELDS["VO3D"])[0]
            vsct = _resolve_vsct_override(vsct_fast, old_id) if vsct_override is not None else vsct_fast
        else:
            root = read_chunk(stream, 0)
            entries = root.entries
            if len(entries) != KINDS or any(e.tag != "VEHC" for e in entries):
                raise ValueError(f"{chnk} is not three VEHC entries")
            _check_vehc_entries(chnk, entries)
            old_id = car_id(stream, entries[0])
            if old_id != new_id:
                patch_ids(stream, entries[0], old_id, new_id)
            vsct = vsct_fast
        table = Entry(tag="VSCT", offset=0, size=len(vsct), version=0, align_log2=4, name=None, payload=vsct)
        buf = io.BytesIO()
        parts = [*entries, table]
        memo = {}
        version = vehicle_spool.output_version(parts, memo, merged=False)
        write_chunk(buf, stream, parts, version, memo)
        data = buf.getvalue()
        return old_id, (bytearray(data) if as_bytearray else data)


def make(
    chnk: Path,
    new_id: int | None,
    host: int | None,
    archive: Path | None,
    out: Path,
    *,
    compression: str = "off",
    vsct_override: VsctSpec | bytes | None = None,
) -> int:
    """Write the package; returns the ID the car had in chnk. new_id None keeps that ID
    (a distributed package: dsfcars.asi writes the listed ID in memory)."""
    old_id, data = make_bytes(chnk, new_id, host, archive, vsct_override=vsct_override)
    if car_compression.normalize_mode(compression) != "off":
        data = car_compression.compress_car_sp(data, compression)
    _fs.write_atomic(out, data)
    return old_id


def add_to_list(list_file: Path, new_id: int, package: Path) -> None:
    """Put "id path" in the list (path relative to the game folder, the list's grandparent's
    parent: <game>/dsfcars/cars/cars.txt); a line with the same ID is replaced."""
    game = list_file.resolve().parent.parent.parent
    rel = package.resolve().relative_to(game)
    lines = list_file.read_text(encoding="ascii").splitlines() if list_file.exists() else []
    lines = [line for line in lines if not line.split() or line.split()[0] != str(new_id)]
    lines.append(f"{new_id} {str(rel).replace('/', chr(92))}")
    list_file.write_text("\n".join(lines) + "\n", encoding="ascii")


def show(package: Path) -> None:
    if package.suffix.lower() == dsfcar.SUFFIX:
        import zipfile

        with zipfile.ZipFile(package) as z:
            print(z.read(dsfcar.MANIFEST).decode("utf-8"), end="")
            for info in z.infolist():
                print(f"{info.filename}: {info.file_size} bytes")
        return
    raw = package.read_bytes()
    if car_compression.is_compressed(raw):
        info = car_compression.parse_dsfz(raw)
        print(f"DSFZ v{info.format_version} codec={info.codec} root=v{info.root_version} ({len(raw)} bytes)")
        for i, e in enumerate(info.entries):
            note = ""
            if i == 0:
                payload = car_compression.inflate_entry(raw, e)
                with io.BytesIO(payload) as ps:
                    note = f"id {_model_id(ps, read_chunk(ps, 0).entries)}"
            print(
                f"{i}: {e.tag} stored {e.stored_size:#x}@{e.stored_offset:#x} "
                f"unpacked {e.size:#x} (span {e.unpacked_size:#x}) align {1 << e.align_log2} {note}"
            )
        print(f"3: VSCT offset {info.vsct_offset:#x} size {info.vsct_size:#x}")
        return
    with io.BytesIO(raw) as stream:
        root = read_chunk(stream, 0)
        for i, e in enumerate(root.entries):
            note = f"id {car_id(stream, e)}" if i == 0 and e.tag == "VEHC" else ""
            print(f"{i}: {e.tag} offset {e.offset:#x} size {e.size:#x} align {1 << e.align_log2} {note}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="write one car's package")
    m.add_argument("--chnk", type=Path, required=True, help="port_batch's work/<media>.chnk")
    m.add_argument("--id", type=int, required=True, help="model ID the package gets (1..999)")
    m.add_argument("--host", type=int, required=True, help="vanilla host ID (its VSCT records are copied)")
    m.add_argument("--dsf", type=Path, default=Path("out/vanilla/Install/dngvehicles.sp"), help="vanilla archive")
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--list", type=Path, help="list file to add the package to (<game>/dsfcars/cars/cars.txt)")
    m.add_argument(
        "--car-compression",
        choices=car_compression.CHOICES,
        default="off",
        help="compress car.sp as DSFZ v1 (default: off for direct make)",
    )
    s = sub.add_parser("show", help="list a package's entries (.sp) or its manifest and members (.dsfcar)")
    s.add_argument("package", type=Path)
    p = sub.add_parser("pack", help="distributed packages (.dsfcar) from a port_batch build")
    p.add_argument("--build", type=Path, required=True, help="the build folder (dngvehicles.json, work/, pack/)")
    p.add_argument("--media", action="append", default=[], help="a car's media name (repeat); none: every car")
    p.add_argument("--out", type=Path, required=True, help="folder for <key>.dsfcar")
    p.add_argument("--version", type=int, default=1, help="the packages' version (higher replaces lower)")
    p.add_argument("--iso", type=Path, action="append", help="Forza disc images (names, logos); default assets/")
    p.add_argument("--builder", help="builder version recorded in source.builder (default: from the build or checkout)")
    car_compression.add_option(p)
    v = sub.add_parser("validate", help="check .dsfcar packages")
    v.add_argument("packages", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.cmd == "pack":
        media = args.media or [c["media"] for c in json.loads((args.build / "dngvehicles.json").read_text())["cars"]]
        dsfcar.pack(
            args.build,
            media,
            args.out,
            args.version,
            args.iso,
            builder=args.builder,
            compression=args.car_compression,
        )
        return
    if args.cmd == "validate":
        bad = 0
        for path in args.packages:
            problems = dsfcar.validate(path)
            print(f"{path}: {'ok' if not problems else 'INVALID'}")
            for line in problems:
                print(f"  {line}")
            bad += bool(problems)
        sys.exit(1 if bad else 0)
    if args.cmd == "make":
        old = make(args.chnk, args.id, args.host, args.dsf, args.out, compression=args.car_compression)
        print(f"{args.out}: ID {old} -> {args.id}, host {args.host}")
        if args.list:
            add_to_list(args.list, args.id, args.out)
            print(f"{args.list}: {args.id} added")
    else:
        show(args.package)


if __name__ == "__main__":
    main()
