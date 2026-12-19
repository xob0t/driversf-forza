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

from dsfforza.build import _fs, dsfcar
from dsfforza.build.clone_vehicle import ID_FIELDS, patch_ids, read_leaf
from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import Entry, read_chunk, walk, write_chunk
from dsfforza.formats.vehicles import VSCT_RECORD, find

KINDS = 3
_VSCT_CACHE: dict[tuple[str, int, int], dict[int, bytes]] = {}


def car_id(stream, vehc: Entry) -> int:
    """The model ID the full VEHC holds (its VO3D's first u32, clone_vehicle.ID_FIELDS)."""
    for _, entry in walk(vehc.children or []):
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


def make_bytes(chnk: Path, new_id: int | None, host: int, archive: Path) -> tuple[int, bytes]:
    """Build the package .sp bytes in memory; returns (old_id, sp_bytes)."""
    if new_id is not None and not 1 <= new_id <= 999:
        raise ValueError("a base model ID is 1..999 (the LOD request adds 1000 and 2000)")
    vsct = host_vsct(archive, host)
    with chnk.open("rb") as stream:
        if new_id is None:
            # No ID patching needed: read root at depth=0 so VEHC blobs copy raw, and read
            # only NONR/VO3D of entries[0] to obtain old_id.
            root = read_chunk(stream, 0, depth=0)
            entries = root.entries
            if len(entries) != KINDS or any(e.tag != "VEHC" for e in entries):
                raise ValueError(f"{chnk} is not three VEHC entries")
            vehc0 = read_chunk(stream, entries[0].offset, depth=2)
            nonr = find(vehc0.entries, "NONR")
            vo3d = find(nonr.children or [], "VO3D")
            old_id = struct.unpack_from("<I", read_leaf(stream, vo3d), ID_FIELDS["VO3D"])[0]
        else:
            root = read_chunk(stream, 0)
            entries = root.entries
            if len(entries) != KINDS or any(e.tag != "VEHC" for e in entries):
                raise ValueError(f"{chnk} is not three VEHC entries")
            old_id = car_id(stream, entries[0])
            if old_id != new_id:
                patch_ids(stream, entries[0], old_id, new_id)
        table = Entry(tag="VSCT", offset=0, size=len(vsct), version=0, align_log2=4, name=None, payload=vsct)
        buf = io.BytesIO()
        parts = [*entries, table]
        memo = {}
        version = vehicle_spool.output_version(parts, memo, merged=False)
        write_chunk(buf, stream, parts, version, memo)
        return old_id, buf.getvalue()


def make(chnk: Path, new_id: int | None, host: int, archive: Path, out: Path) -> int:
    """Write the package; returns the ID the car had in chnk. new_id None keeps that ID
    (a distributed package: dsfcars.asi writes the listed ID in memory)."""
    old_id, data = make_bytes(chnk, new_id, host, archive)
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
    with package.open("rb") as stream:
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
    s = sub.add_parser("show", help="list a package's entries (.sp) or its manifest and members (.dsfcar)")
    s.add_argument("package", type=Path)
    p = sub.add_parser("pack", help="distributed packages (.dsfcar) from a port_batch build")
    p.add_argument("--build", type=Path, required=True, help="the build folder (dngvehicles.json, work/, pack/)")
    p.add_argument("--media", action="append", default=[], help="a car's media name (repeat); none: every car")
    p.add_argument("--out", type=Path, required=True, help="folder for <key>.dsfcar")
    p.add_argument("--version", type=int, default=1, help="the packages' version (higher replaces lower)")
    p.add_argument("--iso", type=Path, action="append", help="Forza disc images (names, logos); default assets/")
    p.add_argument("--builder", help="builder version recorded in source.builder (default: from the build or checkout)")
    v = sub.add_parser("validate", help="check .dsfcar packages")
    v.add_argument("packages", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.cmd == "pack":
        media = args.media or [c["media"] for c in json.loads((args.build / "dngvehicles.json").read_text())["cars"]]
        dsfcar.pack(args.build, media, args.out, args.version, args.iso, builder=args.builder)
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
        old = make(args.chnk, args.id, args.host, args.dsf, args.out)
        print(f"{args.out}: ID {old} -> {args.id}, host {args.host}")
        if args.list:
            add_to_list(args.list, args.id, args.out)
            print(f"{args.list}: {args.id} added")
    else:
        show(args.package)


if __name__ == "__main__":
    main()
