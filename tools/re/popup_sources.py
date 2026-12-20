"""Cross-check indexed lamp alternatives against tools/re/forza_animation.py's clip inventory."""

import argparse
import json
import zlib
from pathlib import Path

from tools.re import forza_animation as survey

from dsfforza import REPO
from dsfforza.build import gentle, jobpool, port_car
from dsfforza.convert import forza2dsf
from dsfforza.formats import carbin, forza_gr2


def pairs(sections):
    """Report per-LOD triangles, including placeholders and pairs with no shared draw."""
    names = {section.name.casefold() for section in sections}
    for raised in sections:
        if not forza2dsf.raised_lamp(raised.name, names):
            continue
        base = raised.name.casefold()[:-2]
        for lowered in sections:
            if lowered.name.casefold() in (base, base + "down"):
                yield lowered, raised


def counts(section):
    result = {}
    for sub in section.subsections:
        n = len(sub.tri_array())
        if n:
            result[sub.lod] = result.get(sub.lod, 0) + n
    return result


def alternatives(path, data, db, media):
    parsed = carbin.parse_full(data)
    if not parsed.complete:
        raise ValueError(f"incomplete {path}")
    found = list(pairs(parsed.sections))
    if not found:
        return []
    stock = forza2dsf.vanilla_sections(parsed.sections, name=media, gamedb=db)
    return [
        {
            "down": a.name,
            "up": b.name,
            "closed": counts(a),
            "open": counts(b),
            "selected": [s.name for s in stock if s is a or s is b],
        }
        for a, b in found
    ]


def extra_members(archive, files, media, model):
    # The independent LOD0 carbin can contain only the up side. The
    # corresponding lowered draw can be in the cockpit carbin instead.
    result = {}
    name = media.lower() + "_lod0.carbin"
    if name in files:
        parsed = carbin.parse_full(archive.read(files[name]))
        if not parsed.complete:
            raise ValueError(f"incomplete {name}")
        result["lod0"] = {
            s.name: counts(s)
            for s in parsed.sections
            if s.name.lower().startswith(("headlight", "glasslhl", "glassrhl"))
        }
    if not model and survey.ANIMATION in files:
        groups = forza_gr2.read_animation(archive.read(files[survey.ANIMATION])).groups
        result["other_headlight_groups"] = {
            name: [
                bone
                for bone, t in tracks.items()
                if any(len(c.controls) > 1 for c in (t.orientation, t.position, t.scale))
            ]
            for name, tracks in groups.items()
            if "headlight" in name.casefold()
        }
    return result


def inventory(row, animation):
    media = row["media"]
    folder = port_car.car_folder(REPO / "out/cache", row["game"], media)
    found = {}
    model = animation.get("models", {}).get("headlight")
    handle, archive, prefix = port_car.open_car_zip(survey.source_for(row, REPO / "assets"))
    try:
        files = {i.filename.replace("\\", "/").lower().removeprefix(prefix): i for i in archive.entries()}
        db = REPO / "out/db" / (row["game"].lower() + "_gamedb.slt")
        for suffix in ("", "_cockpit"):
            path = folder / f"{media}{suffix}.carbin"
            key = path.name.lower()
            if suffix and key not in files:
                continue
            data = path.read_bytes()
            if zlib.crc32(data) != files[key].CRC:
                raise ValueError(f"cache differs from source: {path}")
            if matches := alternatives(path, data, db, media):
                found[path.name] = matches
        if not model and not found:
            return None
        extra = extra_members(archive, files, media, model)
    finally:
        handle.close()
    return {
        "media": media,
        "game": row["game"],
        "host": row["host"],
        "pairs": found,
        **extra,
        "tracks": [d["section"] for d in model["draws"] if d["lod"] == 1] if model else [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--paths", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("popup survey"):
        rows = json.loads((args.build / "dngvehicles.json").read_bytes())["cars"]
        animations = {(r["media"], r["game"]): r for r in json.loads(args.paths.read_bytes())}
        result = []
        for row in rows:
            info = inventory(row, animations[row["media"], row["game"]])
            if info:
                result.append(info)
                print(info["media"], info["game"], info["host"], info["tracks"], info["pairs"], flush=True)
        print(len(rows), len(result))
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
