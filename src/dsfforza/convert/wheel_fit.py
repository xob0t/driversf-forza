"""How each wheel of a built car sits in its arch, as the game draws it (research/wheels.md,
"Wheel fit").

For every wheel of a car in a built archive (`wheel_clearance.load_car`: the clean exterior
entry's body, the drawn wheel part's radius, width and tyre centre, the hub table, the VO3D):

- the wheel at rest: the hub moved up by the engine's static wheel offset
  (`wheel_clearance.rest_offsets`, the model `forza2dsf.settle_wheels` uses), plus the tyre's
  centre offset;
- its arch as it is seen from the side: the body (sampled every ARCH_CELL / 2) as an
  orthographic side view, per ARCH_CELL square the outermost surface, the tyre a disc at its
  outer face hiding what lies inside it and inboard of that face (side_depth); along
  each ray from the tyre's centre (ARCH_BIN_DEG apart, ARCH_RAY_DEG behind to ahead of straight
  up, from ARCH_INNER to ARCH_REACH tyre radii) the arch's edge is where the visible surface
  first steps out from the wheel well to the fender, at half the step (step_edge, arch_edge;
  the first climb at least half as high as the ray's biggest, so a wider body farther out,
  the cabin's sides of a mid-engined car, isn't taken for the fender). That is the
  outline the eye sees; the nearest body point per ray was often the well liner, inside it, and
  read the S7 04's arch top 43 mm low against the game. A circle fitted to the edge points
  (least squares), the rays cast again from its centre, ARCH_ROUNDS rounds;
- the measures:
  - `fore_aft_mm`: the arch centre ahead (+) or behind (-) the tyre's centre, along the car:
    the median midpoint of the arch's front and rear edges (arch_sides) at heights from 0.3 to
    0.9 tyre radii above the tyre's centre;
  - `top_gap_mm`: from the tyre's top to the arch's edge straight above its centre; negative
    is a tyre over the edge;
  - `lateral_mm`: the tyre's outer face outboard (+) or inboard (-) of the fender line: the
    outermost crest of the arch's edge step on the rays within ARCH_LIP_DEG of straight up
    from the tyre's centre;
  - `arch_up_mm`, `arch_radius`, `lip_rms_mm`, `lips`: the fitted circle's centre above the
    tyre's centre, its radius, the edge points' spread about it (a large one: no round arch),
    their number.

These are the measurement's geometry, not rules of the converter: the ray fan covers a round
arch's opening without reaching the bumpers, the cells are as fine as the body's sampling
needs. Vanilla cars measured the same way give each measure's spread (`survey` on the vanilla
archive), the yardstick a port is compared with. Checked against in-game shots
(research/wheels.md, "Wheel fit").

Usage:
    uv run dsff wheel_fit car out/build/dngvehicles.sp 644 [--report out/build/batch-report.json]
    uv run dsff wheel_fit survey out/vanilla/Install/dngvehicles.sp --out out/wf/vanilla.tsv
    uv run dsff wheel_fit survey out/build/dngvehicles.sp --report out/build/batch-report.json --out out/wf/ports.tsv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np

from dsfforza.convert import wheel_clearance as wc
from dsfforza.convert.forza2dsf.wheels import (  # noqa: F401 - re-exported for callers/tests
    ARCH_BIN_DEG,
    ARCH_CELL,
    ARCH_INNER,
    ARCH_LIP_DEG,
    ARCH_MIN_LIPS,
    ARCH_RAY_DEG,
    ARCH_REACH,
    ARCH_ROUNDS,
    ARCH_SIDE_HEIGHTS,
    VANILLA_BAND,
    arch_edge,
    arch_fit_wheel,
    arch_sides,
    arch_vertical_offset,
    fit_arch,
    in_band,
    measure_wheel,
    side_depth,
    step_edge,
)


@dataclass
class Fit:
    media: str
    id: int
    wheel: str
    radius: float
    width: float
    rest_up_mm: float
    fore_aft_mm: float | None
    arch_up_mm: float | None
    arch_radius: float | None
    top_gap_mm: float | None
    lateral_mm: float | None
    lip_rms_mm: float | None
    lips: int

    def cells(self) -> list[str]:
        out = []
        for f in fields(self):
            v = getattr(self, f.name)
            out.append(
                ""
                if v is None
                else f"{v:.4f}"
                if f.name in ("radius", "width", "arch_radius")
                else f"{v:.1f}"
                if isinstance(v, float)
                else str(v)
            )
        return out


HEADER = [f.name for f in fields(Fit)]


def measure(car: wc.Car, media: str = "") -> list[Fit]:
    """Every wheel of the car at rest in its arch."""
    fronts = [w.hub[2] for w in car.wheels if w.front]
    rears = [w.hub[2] for w in car.wheels if not w.front]
    rest = wc.rest_offsets(car.params, sum(fronts) / len(fronts), sum(rears) / len(rears))
    out = []
    for w in car.wheels:
        up = rest["front" if w.front else "rear"]
        centre = w.hub + np.array([0.0, up, 0.0]) + w.offset
        side = 1.0 if w.hub[0] > 0 else -1.0
        m = measure_wheel(car.body, centre, w.radius, w.width, side)
        mm = [None if v is None else v * 1000 for v in (m or (None,) * 6 + (0,))[:6]]
        fore, arch_up, _, top, lateral, rms = mm
        out.append(
            Fit(
                media,
                car.spool_id,
                w.name,
                w.radius,
                w.width,
                up * 1000,
                fore,
                arch_up,
                None if not m or m[2] is None else m[2],
                top,
                lateral,
                rms,
                m[6] if m else 0,
            )
        )
    return out


# --- CLI ------------------------------------------------------------------------------


def archive_ids(stream, entries) -> list[int]:
    """The spool IDs of the archive's vehicles that have a clean exterior entry (kind 2)."""
    from dsfforza.formats.vehicle_mesh import payload
    from dsfforza.formats.vehicles import find, parse_sslp

    ssic = find(entries, "SSIC")
    records = parse_sslp(payload(stream, find(find(ssic.children, "NONR").children, "SSLP")))
    ids = {sid for sid, _, _ in records}
    return sorted(sid for sid in ids if sid < 1000 and sid + 2000 in ids)


def _names(report: Path | None) -> dict[int, str]:
    if report is None:
        return {}
    data = json.loads(Path(report).read_text(encoding="utf-8"))
    return {c["spool_id"]: c["media"] for c in data.get("ok", [])}


def _rows(archive: Path, ids, names: dict[int, str], stream, entries):
    for sid in ids:
        try:
            car = wc.load_car(archive, sid, entries, stream)
            if len(car.wheels) != 4:
                continue
            yield from measure(car, names.get(sid, str(sid)))
        except Exception as error:  # noqa: BLE001 - printed; one broken car must not stop a survey
            print(f"{sid}: {error}", file=sys.stderr)


def cmd_car(args) -> None:
    from dsfforza.formats.chnk import read_root

    with Path(args.archive).open("rb") as stream:
        entries = read_root(stream).entries
        print("\t".join(HEADER))
        for row in _rows(args.archive, args.ids, _names(args.report), stream, entries):
            print("\t".join(row.cells()))


def cmd_survey(args) -> None:
    from dsfforza.formats.chnk import read_root

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    names = _names(args.report)
    with Path(args.archive).open("rb") as stream, out.open("w", encoding="utf-8", newline="\n") as f:
        entries = read_root(stream).entries
        ids = args.ids or (sorted(names) if names else archive_ids(stream, entries))
        f.write("\t".join(HEADER) + "\n")
        for n, row in enumerate(_rows(args.archive, ids, names, stream, entries)):
            f.write("\t".join(row.cells()) + "\n")
            if n % 100 == 0:
                f.flush()
                print(f"{row.media} {row.wheel}", flush=True)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="dsff wheel_fit", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("car", help="print one or more cars' wheels")
    a.add_argument("archive", type=Path)
    a.add_argument("ids", type=int, nargs="+")
    a.add_argument("--report", type=Path, help="batch-report.json, for the cars' names")
    a.set_defaults(func=cmd_car)
    a = sub.add_parser("survey", help="every four-wheeled vehicle of an archive into a TSV")
    a.add_argument("archive", type=Path)
    a.add_argument("--report", type=Path, help="batch-report.json: its cars and names (default: every vehicle)")
    a.add_argument("--ids", type=int, nargs="*")
    a.add_argument("--out", type=Path, required=True)
    a.set_defaults(func=cmd_survey)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
