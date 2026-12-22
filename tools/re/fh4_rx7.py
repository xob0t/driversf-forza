"""Local FH4 geometry experiment for the FH1 RX-7. See research/fh4.md."""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import io
import json
import math
import os
import sqlite3
import struct
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import numpy as np

from dsfforza import REPO
from dsfforza.build import builder_version, jobpool, port_batch, port_car
from dsfforza.convert import dsf_materials
from dsfforza.formats import carbin

MEDIA = "MAZ_RX7_97"
# ForzaTech-extraction-tools d126767b, scripts/carbin_importer.py, normalized LF.
READER = "edb0636ece7ff59473c637618100561837224c424941d395030145ebefaeec84"


def reader():
    """Use the pinned local Blender importer's data classes without running its scene/UI code."""
    path = REPO / "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"
    source = path.read_text(encoding="utf-8")
    if hashlib.sha256(source.encode()).hexdigest() != READER:
        raise ValueError(f"Need ForzaTech-extraction-tools d126767b at {path}")
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    # Reference importer settings for Horizon, all seven LOD bits, no Blender materials.
    ns = {
        "io": io,
        "os": os,
        "math": math,
        "struct": struct,
        "UUID": UUID,
        "defaultdict": defaultdict,
        "series": 2,
        "series_is_weak": False,
        "use_materials": False,
        "shader_processor": 0,
        "requested_level_of_detail": 127,
    }
    exec(compile(tree, str(path), "exec"), ns)
    # The importer keeps views into parent BytesIO streams. Keep the backing bytes alive instead.
    ns["BinaryStream"].__getitem__ = lambda self, key: memoryview(self._stream.getvalue())[key]
    return ns


def stock(scene):
    for part in scene.upgradable_parts:
        ids = {u.id for u in part.upgrades.values() if u.is_stock and u.parent_is_stock}
        for item in part.models:
            if ids.intersection(item.upgrade_ids):
                yield item.model
    yield from scene.part_wheels.models


def models(archive, ns, ordinal):
    paths = {f"game:/media/cars/{MEDIA}/{n}".lower(): n for n in archive.namelist()}
    stream = ns["BinaryStream"](archive.read(MEDIA + ".carbin"))
    scene = ns["CarScene"]()
    scene.deserialize(stream)
    if scene.media_name.lower() != MEDIA.lower() or scene.ordinal != ordinal or stream.read():
        raise ValueError("FH4 scene does not match FH1 or has unread data")
    for md in stock(scene):
        if not md.draw_groups & 1:  # exterior
            continue
        if md.type == "Wheels" and md.bone_name != "spindleLF":
            continue
        name = paths[md.path.lower().replace("\\", "/")]
        model = ns["Modelbin"]()
        # Modelbin.deserialize in this revision reads the importer's global s.
        ns["s"] = ns["BinaryStream"](archive.read(name))
        model.deserialize(ns["s"])
        yield md, model


# The two scenes name the same panel differently. Keep the FH1 animation and damage links.
PANELS = {
    "bumperf": "bumperFa",
    "bumperr": "bumperRa",
    "hood": "hooda",
    "trunk": "trunk",
    "wingmirrorl": "mirrorL",
    "wingmirrorr": "mirrorR",
    "headlightl": "headlightL",
    "headlightr": "headlightR",
    "glasslf": "glassLF",
    "glassrf": "glassRF",
    # FH1 splits the front and rear panes between window and black_glass
    # in separate sections. Keep each pair intact (research/fh4.md).
    "doorlf": "body",
    "doorrf": "body",
    "mirrorbasel": "body",
    "mirrorbaser": "body",
    "fenders": "body",
    "fendersvent": "body",
    "body": "body",
}


def target(md, mesh, material):
    if md.type == "Wheels":
        # Reference importer skips the wheel's transparent blur pass. DSF makes its own.
        if mesh.render_pass & 4 or material.startswith("blur"):
            return None
        return "wheel", "rim" if material == "wheel_emblem" else material
    if material == "carpaint":
        # The FH1 "body" route would project nodamage.xds onto these unrelated UVs.
        # The body prefix selects DSF paint without FH1 decal artwork.
        technique = "body_fh4"
    elif md.type == "Windows" and material == "gls_window":
        technique = "window"
    else:
        return None
    part = mesh.name.split("_")[0].lower()
    if part not in PANELS:
        return None
    return PANELS[part], technique


def decode(md, model, mesh, shift):
    _, faces, points, normals, _, _ = model.process_mesh(mesh)
    # Blender (-x,-z,y) to FH1 (x,y,-z) is a rotation. Keep the importer's winding.
    xyz = np.asarray(points)[:, [0, 2, 1]] * (-1, 1, 1)
    nrm = np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1)
    if md.type == "Wheels":
        xyz[:, 0] -= shift  # FH4 LF origin is the outer face. FH1 wheel origin is the tyre centre.
    elif md.bone_name != "<root>":
        raise ValueError(f"unexpected part transform {md.bone_name}")
    if not (np.isfinite(xyz).all() and np.isfinite(nrm).all()):
        raise ValueError(f"non-finite {mesh.name}")
    # DSF assigns uniform paint, wheel swatches and per-pane glass coordinates downstream.
    vertices = [
        carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), n)
        for p, n in zip(map(tuple, xyz.tolist()), map(tuple, nrm.tolist()), strict=True)
    ]
    indices = np.asarray(faces, dtype=np.int64)
    if (
        indices.ndim != 2
        or indices.shape[1] != 3
        or not len(indices)
        or indices.min() < 0
        or indices.max() >= len(vertices)
    ):
        raise ValueError(f"invalid triangle indices for {mesh.name}")
    return vertices, indices.ravel()


def replace_meshes(section, replacements):
    # Preserve donor UVs and vertex indices for lamps, trim, cockpit and tyre.
    added = []
    for (lod, material), chunks in replacements.items():
        indices = []
        for vertices, local in chunks:
            indices.extend((local + len(section.lod_vertices)).tolist())
            section.lod_vertices.extend(vertices)
        added.append(carbin.SubSection(material, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices))
    lods = {sub.lod for sub in added}

    def keep(sub):
        if sub.lod not in lods:
            return True
        if section.name == "wheel":
            return sub.material in {"tire", "blur_lip", "blur_rim"}
        return sub.material not in {"body", "body_2", "window"}

    section.subsections = [sub for sub in section.subsections if keep(sub)] + added


def graft(prep, archive, log):
    car = prep.car
    if prep.source.game != "FH1" or car.name != MEDIA:
        raise ValueError("Requires the FH1 1997 RX-7")
    with contextlib.closing(sqlite3.connect(prep.gamedb.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        ordinal, width, diameter = db.execute(
            "SELECT Id, FrontTireWidthMM, FrontWheelDiameterIN FROM Data_Car WHERE MediaName=? COLLATE NOCASE", (MEDIA,)
        ).fetchone()
    sections = {sec.name: sec for sec in car.body + car.wheel}
    by_section = defaultdict(lambda: defaultdict(list))
    counts = Counter()
    with zipfile.ZipFile(archive) as z:
        for md, model in models(z, reader(), ordinal):
            wheel = md.type == "Wheels"
            if wheel:
                # Rim morph weights from carbin_importer.py's WheelStyle path.
                model.set_weights(((diameter - 10) / 14, (1 - width / 1000) / 0.9), 1)
            for mesh in model.meshes:
                if not mesh.render_pass & 16 or mesh.material_id < 0:
                    continue
                pair = target(md, mesh, model.materials[mesh.material_id].name)
                if pair is None:
                    continue
                section, technique = pair
                # FH1 wheel has its first tyre at LOD2. Its LOD4/5 only draw speed blur.
                # FH4 bit 0 is SLOD, bit 1 is LOD0. Use LOD0 for the close view.
                levels = {2: 0, 3: 3} if wheel else {1: 0, 2: 2, 3: 3, 4: 4, 5: 5}
                # Keep the cover at the detail of the lamp internals. LOD1 has
                # the same 102 points as the donor cap on each side (research/fh4.md).
                if md.type == "PrimaryLights":
                    levels[1] = 1
                for dest, src in levels.items():
                    if mesh.levels_of_detail & md.levels_of_detail & (2 << src):
                        chunk = decode(md, model, mesh, width / 2000)
                        by_section[section][dest, technique].append(chunk)
                        counts[section, dest] += len(chunk[1]) // 3
    for name in sorted(set(PANELS.values()) | {"wheel"}):
        if not counts[name, 2 if name == "wheel" else 1]:
            raise ValueError(f"No FH4 close mesh for {name}")
        replace_meshes(sections[name], by_section[name])
    for name, levels in sorted(by_section.items()):
        detail = ", ".join(f"LOD{lod} {counts[name, lod]}" for lod in sorted({lod for lod, _ in levels}))
        log(f"FH4 {name} triangles by destination slot: {detail}")
    return prep


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--control", action="append", default=[])
    args = parser.parse_args()
    if not args.archive.is_file():
        parser.error("The input must be the FH4 MAZ_RX7_97.zip file")
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("Use a fresh output folder so the probe cannot replace an existing build")
    prepare = port_car.prepare_car
    workers = port_batch.run_workers

    def prepare_hybrid(opts, source, media, isos, log):
        return graft(prepare(opts, source, media, isos, log), args.archive, log)

    def run(jobs, work, parallel, log=print, progress=None):
        rest = [j for j in jobs if j["media"] != MEDIA]
        results = workers(rest, work, parallel, log, progress) if rest else {}
        for job in jobs:
            if job["media"] != MEDIA:
                continue
            # A scoped in-process worker keeps this experiment out of the production CLI.
            # The surrounding batch still owns the merge, lint, garage renders and packages.
            job["probe_attempts"] = None
            path = work / f"{MEDIA}.job.json"
            path.write_text(json.dumps(job, indent=1), encoding="utf-8")
            with (
                jobpool.acquire(MEDIA, port_batch.WORKER_RAM),
                patch.object(port_car, "prepare_car", prepare_hybrid),
                # The FH1 wheel atlas has no matching UVs on these meshes. Use DSF wheel swatches.
                patch.object(dsf_materials.Texturing, "wheel_texture", return_value=False),
            ):
                code = port_batch._run_worker_job(path, work / f"{MEDIA}.log")
            report = port_batch.worker_report(work, MEDIA, code)
            if code:
                raise RuntimeError(report.get("traceback", report))
            results[MEDIA] = report
        return results

    controls = [arg for car in args.control for arg in ("--car", car)]
    with (
        patch.object(port_batch, "run_workers", run),
        patch.object(port_batch, "remember_seconds", return_value=None),
        patch.object(port_batch, "remember_attempts", return_value=None),
        patch.object(builder_version, "current", return_value="FH4 probe" + builder_version.DIRTY),
    ):
        port_batch.main(
            [
                "build",
                "--out",
                str(args.out),
                "--car",
                MEDIA + "@fh1",
                *controls,
                "--cache",
                str(args.out / "cache"),
                "--no-store",
                "--no-pack-reuse",
                "--gui",
                "--packages",
                "--jobs",
                "2",
            ]
        )


if __name__ == "__main__":
    main()
