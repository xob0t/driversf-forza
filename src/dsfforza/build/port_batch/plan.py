"""Merge plans and chunk sources for garage renders."""

from __future__ import annotations

import json
from pathlib import Path

from dsfforza.build.port_batch._merge import merged_view
from dsfforza.formats import vehicle_spool


def write_plan(path: Path, dsf: Path, plan: list[dict]) -> Path:
    """The merge plan `upvh lint-many --plan` reads (merged_view's arguments)."""
    path.write_text(json.dumps({"vanilla": str(dsf), "cars": plan}, indent=1) + "\n", encoding="utf-8")
    return path


def read_plan(path: Path) -> tuple[Path, list[dict]]:
    """The vanilla archive and the cars of a merge plan file (write_plan).

    When the plan's build folder owns `work/`, each car's chunk resolves to that
    `work/<name>` so a promoted or moved build never reads from a stale or reused
    staging folder (#939). A `remerge` build has no `work/` of its own and keeps its
    recorded chunk paths, anchoring relative paths to the plan's checkout."""
    plan_path = Path(path)
    data = json.loads(plan_path.read_text(encoding="utf-8"))
    cars = data["cars"]
    work = plan_path.parent / "work"
    if work.is_dir():
        for car in cars:
            car["chunk"] = str(work / Path(car["chunk"]).name)
    else:
        root: Path | None = None
        for car in cars:
            chunk = Path(car["chunk"])
            if not chunk.is_absolute():
                if root is None:
                    root = next((p for p in plan_path.resolve().parents if (p / ".git").exists()), plan_path.parent)
                car["chunk"] = str(root / chunk)
    return Path(data["vanilla"]), cars


class DirectChunks:
    """Maps each spool ID to `(vanilla_sp, car_chunk)` so garage renders read the car's
    own VEHC entries straight from its `.chnk` file and shared materials/textures from the
    vanilla archive without writing multi-GiB shard archives to disk."""

    def __init__(self, dsf: Path, plan: list[dict]):
        self.dsf = Path(dsf)
        self.by_id = {c["spool_id"]: (self.dsf, Path(c["chunk"])) for c in plan}

    def __call__(self, cars: list[dict]) -> dict[int, tuple[Path, Path]]:
        return {c["spool_id"]: self.by_id[c["spool_id"]] for c in cars if c["spool_id"] in self.by_id}

    def close(self) -> None:
        pass


class Shards:
    """Archives of the vanilla one plus some of the cars, each within one CHNK
    (chnk.SIZE_LIMIT), for the garage renders when the merged archive isn't written:
    called with the cars gui_assets.build renders, it writes archives holding them into
    `folder` and returns {spool ID: its archive}. A render reads the car's own three
    VEHC entries and the SSIC's shared materials and textures (car_render._load_scene);
    register_clones changes only SSIC's SSLP and VSCT, so a car draws the same from a
    shard as from the merged archive. close() removes the folder."""

    def __init__(self, dsf: Path, plan: list[dict], folder: Path, log=print, limit: int | None = None):
        from dsfforza.formats.chnk import SIZE_LIMIT

        self.dsf, self.plan, self.folder, self.log = Path(dsf), plan, Path(folder), log
        self.limit = SIZE_LIMIT if limit is None else limit
        self.paths: dict[int, Path] = {}
        self.written = 0

    def __call__(self, cars: list[dict]) -> dict[int, Path]:
        wanted = {c["spool_id"] for c in cars}
        todo = [p for p in self.plan if p["spool_id"] in wanted and p["spool_id"] not in self.paths]
        # Runs of cars (in merge order) whose chunks fit beside the vanilla archive; _write
        # checks each as laid out.
        room = self.limit - self.dsf.stat().st_size
        group, size = [], 0
        for car in todo:
            n = Path(car["chunk"]).stat().st_size
            if group and size + n > room:
                self._write(group)
                group, size = [], 0
            group.append(car)
            size += n
        if group:
            self._write(group)
        return {sid: self.paths[sid] for sid in wanted if sid in self.paths}

    def _write(self, group: list[dict]) -> None:
        from dsfforza.formats.chnk import layout, write_chunk

        stream, entries = merged_view(self.dsf, group)
        try:
            memo: dict = {}
            total = layout(entries, memo)[0]
            if total <= self.limit:
                self.folder.mkdir(parents=True, exist_ok=True)
                path = self.folder / f"dngvehicles-{self.written + 1}.sp"
                with path.open("wb") as handle:
                    write_chunk(handle, stream, entries, vehicle_spool.output_version(entries, memo, merged=True), memo)
                self.written += 1
        finally:
            stream.close()
        if total > self.limit:  # the alignment between entries: split the run
            if len(group) == 1:
                raise ValueError(f"{group[0]['chunk']} and the vanilla archive pass {self.limit} bytes")
            half = len(group) // 2
            self._write(group[:half])
            self._write(group[half:])
            return
        self.log(f"garage renders: {path.name}, {len(group)} cars, {total / 2**30:.2f} GiB")
        for car in group:
            self.paths[car["spool_id"]] = path

    def close(self) -> None:
        import shutil

        shutil.rmtree(self.folder, ignore_errors=True)
