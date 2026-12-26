"""Prepare the VM-only paintprobe configuration and camera override for one archive."""

import argparse
from pathlib import Path

from tools.re import gpch

from dsfforza import REPO
from dsfforza.formats.chnk import read_root
from dsfforza.formats.vehicle_mesh import child, payload


def colour_programs(archive: Path) -> dict[str, str]:
    """Map all first MARCs to PS hashes, including custom shaders in the merged SSIC."""
    with archive.open("rb") as stream:
        entries = read_root(stream).entries
        ids = {
            payload(stream, child(child(material, "MARC"), "MARH"))[16:20]
            for entry in entries
            for material in gpch.find(entry, "MACO")
        }
        ssic = next(entry for entry in entries if entry.tag == "SSIC")
        programs = {}
        for i, program in enumerate(gpch.find(ssic, "GPCH")):
            if payload(stream, child(program, "GPCI"))[:4] in ids:
                for stage, _, code in gpch.shaders(payload(stream, child(program, "GPUS"))):
                    if stage == "ps":
                        programs.setdefault(gpch.fnv(code), f"archive_gp{i}")
    return programs


# Two test cameras in clonetest's car space (+x left, +y up, +z forward).
VIEWS = """local FIXED_VIEWS = {
    front3q = { { 3.5, 2.0, 4.75 }, { 0, 0.65, 0 } },
    rear3q = { { 3.5, 2.0, -4.75 }, { 0, 0.65, 0 } },"""


def prepare(archive: Path, out: Path) -> None:
    programs = colour_programs(archive)
    if len(programs) > 128:  # g_extra in paintprobe.cpp
        raise ValueError("too many colour programs for paintprobe")
    out.mkdir(parents=True, exist_ok=True)
    ini = r"""[probe]
scenario=1
log=C:\Output\headless-%s\paintprobe.log
dir=C:\Output\headless-%s
dump_start_s=35
dump_ms=1500
dump_count=80
draw_cap=512
[scenario_ps]
"""
    (out / "paintprobe.ini").write_text(
        ini + "".join(f"{name}={value}\n" for value, name in programs.items()), encoding="ascii"
    )
    lua = (REPO / "tools/game/lua/dsfcars/clonetest.lua").read_text(encoding="utf-8")
    marker = "local FIXED_VIEWS = {"
    if lua.count(marker) != 1:
        raise ValueError("expected one FIXED_VIEWS table in clonetest.lua")
    (out / "clonetest.lua").write_text(lua.replace(marker, VIEWS), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path, default=REPO / "out/re")
    args = parser.parse_args()
    prepare(args.archive, args.out)
