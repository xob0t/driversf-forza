"""Give a ported car its own Forza engine sound (media swap into a vanilla Wwise bank)."""

from __future__ import annotations

import argparse
import contextlib
import json
import struct
import sys
from pathlib import Path

from dsfforza.formats import wwise_bank as wb
from dsfforza.formats.chnk import read_chunk, write_chunk

from .build import build_sound
from .checks import lint
from .constants import CACHE, DEFAULT_DSF, EMISSION_GROUP, ENGINE_TYPES, MAX_SECONDS
from .forza import _disc_folder, forza_engine, isos_for, package_content_id
from .index import car_namespace, vanilla_index
from .plan import install
from .template import loop_sets, vanilla_sound


def apply(archive: Path, target: Path, spool: int, sound: Path) -> dict:
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.build import port_car
    from dsfforza.formats.vehicles import find

    sbak = (sound / "SBAK.bin").read_bytes()
    vsvh_new = (sound / "VSVH.bin").read_bytes()
    with archive.open("rb") as s:
        root = read_chunk(s, 0)
        entries = root.entries
        nonr_limit, mdxn_max = port_car.vanilla_limits(s, entries)
        done = []
        for sid, index, kind in cv.sslp_records(s, entries):
            if sid - 1000 * kind != spool:
                continue
            vehc = entries[index]
            if not any(c.tag == "VSRT" for c in find(vehc.children, "NONR").children):
                continue
            result = install(vehc, sbak, vsvh_new, s)
            sizes, problems = port_car.check_entry(vehc, kind, nonr_limit, mdxn_max)
            if problems:
                raise SystemExit(f"spool {sid} kind {kind}: " + "; ".join(problems))
            done.append(
                {"spool": sid, "kind": kind, "nonr": hex(sizes["NONR"]), "nonr_limit": hex(nonr_limit[kind]), **result}
            )
        if not done:
            raise SystemExit(f"no VEHC with a VSRT for spool {spool}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            write_chunk(out, s, entries, root.version)
    return {"archive": str(target), "entries": done}


def _cache_tuning(args) -> None:
    from dsfforza.build import forza_roster as roster
    from dsfforza.formats import forza_audio as fa

    images = args.iso or roster.default_images()
    mounts = []
    for game in ("fm4", "fh1"):
        root = args.cache / game
        for path in isos_for(game, images):
            mounts.append((path, _disc_folder(root, path), False))
    if not mounts:
        raise SystemExit("no FH1 or FM4 disc images")
    for pack in roster.unique_packages(roster.dlc_packages(args.dlc)):
        folder = args.cache / "fm4" / "dlc" / package_content_id(pack.path) / "tuning"
        mounts.append((pack.path, folder, True))
    for path, folder, dlc in mounts:
        with contextlib.closing(fa.Source(str(path))) as source:
            fa.cache_tuning(source, folder, dlc=dlc, refresh=True)
        print(f"{path.name} -> {folder}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    warm = sub.add_parser("cache-tuning", help="cache disc and DLC tuning for use with existing FSB/WAV banks")
    warm.add_argument("--iso", type=Path, action="append", help="repeat for each disc (default: assets/*.iso)")
    warm.add_argument("--dlc", type=Path, help="FM4 DLC folder or package (default: assets/)")
    warm.add_argument("--cache", type=Path, default=CACHE, help="sound cache root (default: out/cache/sound)")
    c = sub.add_parser("convert")
    c.add_argument("--car", required=True, help="Forza media name, e.g. MAZ_RX7_97")
    c.add_argument("--game", choices=("fh1", "fm4"), required=True)
    c.add_argument("--host", type=int, default=227, help="vanilla sample-bank vehicle whose bank is the template")
    c.add_argument(
        "--spool",
        type=int,
        default=None,
        help="explicit Wwise ID namespace (default: derived from --game and --car)",
    )
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    c.add_argument(
        "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
    )
    c.add_argument("--package", type=Path, help="a DLC car's own pack file (FM4 DLC), read between discs 1 and 2")
    c.add_argument("--cache", type=Path, default=CACHE)
    c.add_argument(
        "--set-a",
        choices=sorted(EMISSION_GROUP),
        help="emission for set A (VSVH+04, emitter A at the engine marker; default EngineAmbient)",
    )
    c.add_argument(
        "--set-b",
        choices=sorted(EMISSION_GROUP),
        help="emission for set B (VSVH+0C, emitter B at the exhaust marker; default Exhaust)",
    )
    c.add_argument("--max-seconds", type=float, default=MAX_SECONDS[0], help="longest loop kept (NONR budget)")
    c.add_argument("--engine-type", type=int, help="VSVH+4C value (default: the template's)")
    a = sub.add_parser("apply")
    a.add_argument("archive", type=Path)
    a.add_argument("target", type=Path)
    a.add_argument("--spool", type=int, required=True, help="base spool ID of the ported car")
    a.add_argument("--sound", type=Path, required=True, help="a convert --out folder")
    s = sub.add_parser("sets")
    s.add_argument("host", type=int)
    s.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    t = sub.add_parser("templates")
    t.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    li = sub.add_parser("lint")
    li.add_argument("archive", type=Path)
    li.add_argument("--id", type=int, required=True, action="append")
    li.add_argument("--vanilla", type=Path, help="vanilla archive: also check Forza IDs against the reserved ones")
    args = ap.parse_args(argv)

    if args.cmd == "cache-tuning":
        _cache_tuning(args)
    elif args.cmd == "convert":
        from dsfforza.build.forza_roster import default_images

        sbak, vsvh = vanilla_sound(args.dsf, args.host)
        isos = args.iso or default_images()
        forza = forza_engine(args.car, args.game, isos, args.cache, package=args.package)
        reserved = vanilla_index(args.dsf)["reserved"]
        sound = build_sound(
            sbak,
            vsvh,
            forza,
            namespace=car_namespace(args.game, args.car) if args.spool is None else args.spool,
            reserved=reserved,
            tag=f"dsfforza:{args.host}",
            emissions={"A": args.set_a, "B": args.set_b},
            max_seconds=args.max_seconds,
            engine=args.engine_type,
            bank_name=f"dsfforza_{args.game}_{args.car}",
        )
        sound.report.update(car=args.car, game=args.game, template=args.host)
        sound.write(args.out)
        r = sound.report
        for name, st in r["sets"].items():
            print(
                f"set {name}: {st['emission']} from {st['bank']} (gain {st['gain']}, pitch {r['pitch'][name]['pitch']})"
            )
            for row in st["loops"]:
                print(
                    f"  slot {row['slot']} template {row['template_rpm'] or '-':>5} rpm -> {row['forza']:>12} "
                    f"{row['rpm']:>5} rpm {row['seconds']:.2f}s {row['bytes']:#x} B"
                )
        print(
            f"SBAK {r['sbak_bytes']:#x} (template {r['template_sbak_bytes']:#x}), bank {r['bank_id']}, "
            f"VSVH rpm {r['vsvh_rpm_range']}, curves {r['curves']}, ids {r['ids_remapped']} -> {args.out}"
        )
    elif args.cmd == "apply":
        print(json.dumps(apply(args.archive, args.target, args.spool, args.sound), indent=1))
    elif args.cmd == "templates":
        index = vanilla_index(args.dsf)
        print(f"{len(index['reserved'])} reserved IDs (pck: {index['pck']})")
        for sid, row in sorted(index["banks"].items()):
            sets = "+".join(str(len(row["sets"].get(k, []))) for k in "AB")
            print(
                f"{sid:4} {row['name'][:24]:24} {sets:6} SBAK {row['sbak']:#8x} rpm {row['rpm']} "
                f"type {ENGINE_TYPES.get(row['engine_type'], row['engine_type'])}  {row['why'] or 'template'}"
            )
    elif args.cmd == "lint":
        reserved = vanilla_index(args.vanilla)["reserved"] if args.vanilla else None
        bad = 0
        with args.archive.open("rb") as stream:
            entries = read_chunk(stream, 0).entries
            for sid in args.id:
                for ok, message in lint(stream, entries, sid, reserved):
                    bad += not ok
                    print(f"{sid} " + ("ok    " if ok else "FAIL  ") + message)
        sys.exit(1 if bad else 0)
    else:
        sbak, vsvh = vanilla_sound(args.dsf, args.host)
        bank = wb.Bank.parse(sbak)
        lo, hi = struct.unpack_from("<II", vsvh, 0x94)
        print(f"bank {bank.bank_id:08x} VSVH rpm range {lo}..{hi}")
        for name, slots in loop_sets(bank, vsvh).items():
            print(f"set {name}: " + ", ".join(f"{s.rpm:.0f} ({s.media:08x}, {len(s.sounds)} sounds)" for s in slots))
