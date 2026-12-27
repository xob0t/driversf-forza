"""Extract model-script nameplates from cached Forza cars."""

from __future__ import annotations

from pathlib import Path

from dsfforza import REPO

from .badge_match import EMBLEM_PLATE_BOX, _select_emblem_plate, _split_logo_parts
from .emblem_mesh import _extract_emblem_clusters
from .image import Image
from .jobs import _THREAD_RENDER_MAX, _start_render_process
from .strings import dsf_make, stock_model


def _forza_car_cache_dir(media: str, game: str | None = None, cache_root: Path | None = None) -> Path | None:
    import os

    root = cache_root
    if root is None:
        env = os.environ.get("DSFFORZA_CACHE_DIR")
        root = Path(env) if env else REPO / "out" / "cache"
    order = ([game.lower()] if game else []) + [g for g in ("fh1", "fm4") if not game or g != game.lower()]
    for gname in order:
        cand = root / gname / media
        if cand.is_dir():
            return cand
    return None


def _default_gamedbs() -> list[Path]:
    return [p for p in (REPO / "out" / "db" / "fh1_gamedb.slt", REPO / "out" / "db" / "fm4_gamedb.slt") if p.is_file()]


def emblem_nameplate(
    car_dir: Path | None,
    media: str,
    make: str,
    model: str,
    *,
    family: str | None = None,
    logo: Image | None = None,
    gamedbs: list[Path] | None = None,
    max_w: int = EMBLEM_PLATE_BOX[0],
    max_h: int = EMBLEM_PLATE_BOX[1],
) -> Image | None:
    """Extract and style a Forza car's exterior model-script emblem as a `vehicles_font`
    nameplate, or return None to fall back to `nameplate()`. Safe when `car_dir`, `.carbin`,
    `nodamage.xds`, `gamedb.slt` or `logo` is missing (returns None without raising)."""
    if car_dir is None or not Path(car_dir).is_dir():
        return None
    clusters = _extract_emblem_clusters(Path(car_dir), media, gamedbs=gamedbs)
    if not clusters:
        return None
    logo_parts = _split_logo_parts(logo) if logo is not None else []
    return _select_emblem_plate(clusters, make, model, family=family, logo_parts=logo_parts, max_w=max_w, max_h=max_h)


def _emblem_plate_task(args: tuple) -> tuple[str, Image | None]:
    car_dir, media, make, model, family, logo_rgba, gamedbs = args
    logo = Image(*logo_rgba) if logo_rgba is not None else None
    return media, emblem_nameplate(car_dir, media, make, model, family=family, logo=logo, gamedbs=gamedbs)


def _collect_emblem_plates(
    cars: list[dict],
    texts: dict[str, dict],
    models: dict,
    norm_models: dict,
    overrides: dict[str, str],
    logos,
    *,
    jobs: int = 1,
    cache_root: Path | None = None,
) -> dict[str, Image]:
    """Extract Forza emblem nameplates for cars without a vanilla stock plate or `--name` override."""
    gamedbs = _default_gamedbs()
    tasks = []
    for car in cars:
        media = car["media"]
        if media in overrides:
            continue
        t = texts[media]
        key = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        if stock_model(models, key, t["model"], norm_models) is not None:
            continue
        car_dir = _forza_car_cache_dir(media, car.get("game"), cache_root=cache_root)
        if car_dir is None:
            continue
        logo = logos(key) or logos(t["make"])
        logo_rgba = (logo.w, logo.h, bytes(logo.px)) if logo is not None else None
        tasks.append((car_dir, media, t["make"], t["model"], t.get("family"), logo_rgba, gamedbs))
    if not tasks:
        return {}
    if jobs > 1 and len(tasks) > 1:
        from dsfforza.build import jobpool

        wanted = min(jobs, len(tasks))
        if len(tasks) <= _THREAD_RENDER_MAX:
            from concurrent.futures import ThreadPoolExecutor

            slots = jobpool.lease("emblem plates", wanted, 250_000_000)
            try:
                with ThreadPoolExecutor(max_workers=max(1, len(slots))) as ex:
                    results = list(ex.map(_emblem_plate_task, tasks))
            finally:
                for slot in slots:
                    slot.release()
        else:
            with jobpool.executor(wanted, "emblem plates", 250_000_000, initializer=_start_render_process) as ex:
                results = list(ex.map(_emblem_plate_task, tasks, chunksize=max(1, min(8, len(tasks) // max(1, jobs)))))
    else:
        results = [_emblem_plate_task(task) for task in tasks]
    return {media: img for media, img in results if img is not None}
