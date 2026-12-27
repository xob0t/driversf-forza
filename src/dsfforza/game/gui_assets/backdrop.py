"""Recover and cache the garage backdrop from vanilla pictures."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from dsfforza import REPO, _accel
from dsfforza.formats import chnk
from dsfforza.formats import dds as dds_fmt
from dsfforza.game import game_paths

from .backdrop_masks import (
    BACKDROP_FIT_RECALL,
    BACKDROP_MIN_OBS,
    DXT5_BLOCK,
    RGB565_GREY_TOL,
    _backdrop_shadow_pad,
    _dilate_rect,
    _is_greyscale_rgb565,
    _multi_maker_dxt5_ref,
    _snap_dxt5_blocks,
    _vanilla_glyph_masks,
)
from .image import Image, _mask_box
from .jobs import one_blas_thread
from .layout import PANEL, PICTURE_SIZE
from .silhouette import _fit_vanilla_silhouette
from .strings import VEHICLE_STATS_LUA, vanilla_stats
from .tables import _find_picture_in_tables, read_tables, vanilla_file

CACHE = REPO / "out" / "cache" / "gui"
BACKDROP_CACHE = "backdrop-v3.rgba"
BACKDROP_COV_CACHE = "backdrop-v3.cov"
BACKDROP_META_CACHE = "backdrop-v3.meta.json"
BACKDROP_FILLED_CACHE = "backdrop-v3-filled.rgba"
BACKDROP_FILLED_META_CACHE = "backdrop-v3-filled.meta.json"


def vanilla_picture_names() -> list[str]:
    import re

    if not VEHICLE_STATS_LUA.exists():
        return []
    return sorted(set(re.findall(r'Picture1 = "([^"]+)"', VEHICLE_STATS_LUA.read_text(encoding="utf-8"))))


def _vanilla_picture_records(gui: Path) -> list[tuple[str, bytes, np.ndarray]]:
    """[(name, dds_bytes, (H, W, 4) uint8 RGBA)] for every 512 x 256 vanilla Picture1 in `gui`."""
    out = []
    with gui.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        tables = read_tables(stream, root)
        for name in vanilla_picture_names():
            dds = _find_picture_in_tables(stream, root, tables, name)
            if dds is None:
                continue
            w, h, px = dds_fmt.decode_dds(dds)
            if (w, h) == PICTURE_SIZE:
                out.append((name, dds, np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)))
    return out


def vanilla_pictures(gui: Path | None = None) -> list[Image]:
    gui = gui or vanilla_file("Install/gui.sp")
    return [Image.from_array(rgba) for _, _, rgba in _vanilla_picture_records(gui)]


def _harmonic_init(rgb: np.ndarray, known: np.ndarray) -> np.ndarray:
    h, w = known.shape
    u = rgb.astype(np.float64).copy()
    xs = np.arange(w)
    fallback = u[known].mean(axis=0) if known.any() else np.zeros(3, np.float64)
    for y in range(h):
        k = known[y]
        if k.any() and (~k).any():
            kx = xs[k]
            for c in range(3):
                u[y, ~k, c] = np.interp(xs[~k], kx, u[y, k, c])
        elif not k.any():
            u[y] = fallback
    return u


def _harmonic_fill(rgb: np.ndarray, known: np.ndarray, max_iters: int = 5000, tol: float = 1e-3) -> np.ndarray:
    """Discrete Laplace continuation (nabla^2 u = 0) strictly on ~known pixels with Dirichlet
    boundary on `known` and zero-flux Neumann boundary on panel edges; iterates red-black SOR
    until the maximum per-pixel update falls below `tol` (or `max_iters` is reached).
    Parameter-free compositor fallback strictly for unrecoverable cov == 0 interior pixels."""
    hole = ~known
    if not hole.any():
        return rgb.copy()
    h, w = known.shape
    u = _harmonic_init(rgb, known)
    omega = 1.9
    p = np.ascontiguousarray(np.pad(u, ((1, 1), (1, 1), (0, 0)), mode="edge"), dtype=np.float64)
    if _accel.harmonic_fill(p, known, max_iters, omega, tol):
        return np.clip(np.round(p[1:-1, 1:-1]), 0, 255).astype(np.uint8)
    yy, xx = np.indices((h, w))
    parities = (hole & (((yy + xx) & 1) == 0), hole & (((yy + xx) & 1) == 1))
    stride = w + 2
    pf = p.reshape(-1, 3)
    parity_info = []
    for mask in parities:
        ry, rx = np.nonzero(mask)
        idx = (ry.astype(np.intp) + 1) * stride + (rx.astype(np.intp) + 1)
        parity_info.append(
            (
                idx,
                bool(mask[0].any()),
                bool(mask[-1].any()),
                bool(mask[:, 0].any()),
                bool(mask[:, -1].any()),
            )
        )
    for it in range(1, max_iters + 1):
        max_delta = 0.0
        check = it % 25 == 0
        for idx, top, bot, left, right in parity_info:
            if not idx.size:
                continue
            avg = 0.25 * (pf[idx - stride] + pf[idx + stride] + pf[idx - 1] + pf[idx + 1])
            cur = pf[idx]
            delta = omega * (avg - cur)
            pf[idx] = cur + delta
            if top:
                p[0, 1:-1] = p[1, 1:-1]
            if bot:
                p[-1, 1:-1] = p[-2, 1:-1]
            if left:
                p[1:-1, 0] = p[1:-1, 1]
            if right:
                p[1:-1, -1] = p[1:-1, -2]
            if check:
                max_delta = max(max_delta, float(np.abs(delta).max()))
        if check and max_delta < tol:
            break
    return np.clip(np.round(p[1:-1, 1:-1]), 0, 255).astype(np.uint8)


_BACKDROP_WORKER: dict = {}
_PANEL_OUTSIDE_CACHE: dict[tuple[int, int, tuple[int, int, int, int]], tuple[np.ndarray, np.ndarray]] = {}


def _panel_outside(h: int, w: int) -> tuple[np.ndarray, np.ndarray]:
    """Cached `(outside, inside)` boolean masks for `(h, w)` against `PANEL`."""
    key = (h, w, PANEL)
    hit = _PANEL_OUTSIDE_CACHE.get(key)
    if hit is not None:
        return hit
    yy, xx = np.mgrid[0:h, 0:w]
    outside = (xx < PANEL[0]) | (yy < PANEL[1]) | (xx >= PANEL[2]) | (yy >= PANEL[3])
    inside = ~outside
    hit = (outside, inside)
    _PANEL_OUTSIDE_CACHE[key] = hit
    return hit


def _init_backdrop_worker(vanilla_sp: Path, ref_rgb: np.ndarray, ref_known: np.ndarray) -> None:
    from dsfforza.build import gentle

    gentle.set_idle()
    one_blas_thread()
    _BACKDROP_WORKER.update(sp=vanilla_sp, ref_rgb=ref_rgb, ref_known=ref_known)


def _compute_backdrop_obs(
    im: np.ndarray, glyph_m: np.ndarray, ref_rgb: np.ndarray, ref_known: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Compute `(obs_car, obs_valid)` boolean masks for one vanilla picture."""
    from dsfforza.game import car_render as cr

    h, w = im.shape[:2]
    outside, inside = _panel_outside(h, w)
    # Observable solid car pixels inside PANEL outside glyphs:
    # 1) violates the exact RGB565 greyscale invariant (cannot be backdrop or black drop shadow),
    # 2) on ref_known: falls outside the range a black GARAGE_SHADOW (peak 92/255) over ref_rgb
    #    can produce within one 5-bit RGB565 quantization step (RGB565_GREY_TOL = 8).
    non_grey = inside & ~glyph_m & ~_is_greyscale_rgb565(im[..., :3])
    rgb_i = im[..., :3].astype(np.int16)
    peak = cr.GARAGE_SHADOW[3] / 255.0
    lo = np.floor(ref_rgb * (1.0 - peak)) - RGB565_GREY_TOL
    hi = ref_rgb + RGB565_GREY_TOL
    car_on_ref = inside & ref_known & ~glyph_m & ((rgb_i < lo) | (rgb_i > hi)).any(axis=2)
    obs_valid = outside | ((ref_known | non_grey) & ~glyph_m)
    obs_car = (outside & (im[..., 3] >= 250)) | non_grey | car_on_ref
    return obs_car, obs_valid


def _fit_backdrop_car_obs(
    vanilla_sp: Path, sids: list[int], obs_car: np.ndarray, obs_valid: np.ndarray
) -> tuple[np.ndarray, float]:
    """Fit one vanilla car's 3D silhouette from precomputed `(obs_car, obs_valid)` masks."""
    from dsfforza.game import car_render as cr

    h, w = obs_car.shape
    best_iou, best_placed = -1.0, np.zeros((h, w), bool)
    for sid in sids[:3]:
        try:
            scene = cr.load_silhouette(vanilla_sp, sid)
        except KeyError:
            continue
        iou, placed = _fit_vanilla_silhouette(scene, obs_car, obs_valid)
        if iou > best_iou:
            best_iou, best_placed = iou, placed
    box = _mask_box(best_placed)
    ch = (box[3] - box[1]) if box is not None else int(cr.GARAGE_SHADOW[4])
    dilated = _snap_dxt5_blocks(_dilate_rect(best_placed, _backdrop_shadow_pad(ch)))
    recall = float((obs_car & dilated).sum() / max(1, int(obs_car.sum())))
    return dilated, recall


def _fit_backdrop_car(task: tuple[list[int], np.ndarray, np.ndarray]) -> tuple[np.ndarray, float]:
    """Worker: fit one vanilla car's 3D silhouette and return (dxt5_shadow_mask, recall)."""
    sids, im, glyph_m = task
    vanilla_sp: Path = _BACKDROP_WORKER["sp"]
    ref_rgb: np.ndarray = _BACKDROP_WORKER["ref_rgb"]
    ref_known: np.ndarray = _BACKDROP_WORKER["ref_known"]
    obs_car, obs_valid = _compute_backdrop_obs(im, glyph_m, ref_rgb, ref_known)
    return _fit_backdrop_car_obs(vanilla_sp, sids, obs_car, obs_valid)


def _file_stamp(path: Path) -> dict | None:
    if not path.exists():
        return None
    st = path.stat()
    return {"path": str(path.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _backdrop_cache_meta(gui: Path, vanilla_sp: Path, fonts: Path) -> dict:
    from dsfforza.game import car_render as cr

    return {
        "gui": _file_stamp(gui),
        "vanilla_sp": _file_stamp(vanilla_sp),
        "vehicle_stats_lua": _file_stamp(VEHICLE_STATS_LUA),
        "fonts": _file_stamp(fonts),
        "panel": list(PANEL),
        "garage_shadow": list(cr.GARAGE_SHADOW),
        "dxt5_block": DXT5_BLOCK,
        "rgb565_grey_tol": RGB565_GREY_TOL,
        "fit_recall": BACKDROP_FIT_RECALL,
        "min_obs": BACKDROP_MIN_OBS,
    }


def _apply_compositor_fill(img: Image, coverage: np.ndarray, panel: tuple[int, int, int, int] = PANEL) -> Image:
    """Fill strictly unseen (`coverage == 0`) panel pixels for garage-card compositing via
    parameter-free harmonic continuation (`_harmonic_fill`) so narrow/low cars and glass do
    not punch transparent holes where no vanilla picture exposes the backdrop."""
    x0, y0, x1, y1 = panel
    arr = img.array().copy()
    known = (coverage[y0:y1, x0:x1] >= BACKDROP_MIN_OBS) & (arr[y0:y1, x0:x1, 3] > 0)
    if (~known).any():
        arr[y0:y1, x0:x1, :3] = _harmonic_fill(arr[y0:y1, x0:x1, :3], known)
        arr[y0:y1, x0:x1, 3] = 255
    return Image.from_array(arr)


def recover_backdrop_from_masks(
    pictures: np.ndarray,
    masks: np.ndarray,
    panel: tuple[int, int, int, int] = PANEL,
    *,
    min_obs: int = BACKDROP_MIN_OBS,
    fill_unknown: bool = False,
) -> tuple[Image, np.ndarray]:
    """Recover the shared backdrop photo from `(N, H, W, 4)` uint8 pictures and `(N, H, W)`
    boolean exclusion masks (True = covered by car/shadow/glyph).

    Inside `panel`, every pixel with at least `min_obs` unmasked opaque observations gets the
    exact pixelwise median of its unmasked RGB observations and `alpha = 255`. Pixels with
    fewer than `min_obs` unmasked observations keep their true count in the returned `(H, W)`
    uint8 coverage array and stay explicitly unknown (`RGB = (0, 0, 0), alpha = 0`) unless
    `fill_unknown=True`, in which case `_harmonic_fill` continues those unknown pixels."""
    _, h, w, _ = pictures.shape
    x0, y0, x1, y1 = panel
    med_cov = _accel.backdrop_median(pictures, masks, panel, min_obs)
    if med_cov is not None:
        med, cov_panel = med_cov
        ok = cov_panel >= min_obs
    else:
        unmasked = (~masks[:, y0:y1, x0:x1]) & (pictures[:, y0:y1, x0:x1, 3] >= 250)
        cov_panel = np.minimum(255, unmasked.sum(axis=0)).astype(np.uint8)
        ok = cov_panel >= min_obs
        med = np.zeros((y1 - y0, x1 - x0, 3), np.uint8)
        if ok.any():
            rgb = pictures[:, y0:y1, x0:x1, :3].astype(np.float32)
            rgb[~unmasked] = np.nan
            med[ok] = np.round(np.nanmedian(rgb[:, ok], axis=0)).astype(np.uint8)
    out = np.zeros((h, w, 4), np.uint8)
    if fill_unknown:
        out[y0:y1, x0:x1, :3] = _harmonic_fill(med, ok)
        out[y0:y1, x0:x1, 3] = 255
    else:
        out[y0:y1, x0:x1, :3] = med
        out[y0:y1, x0:x1, 3] = np.where(ok, 255, 0).astype(np.uint8)
    coverage = np.zeros((h, w), np.uint8)
    coverage[y0:y1, x0:x1] = cov_panel
    return Image.from_array(out), coverage


def _load_backdrop_cache(cdir: Path, expected_meta: dict) -> tuple[Image, np.ndarray] | None:
    import hashlib
    import json

    cached_rgba = cdir / BACKDROP_CACHE
    cached_cov = cdir / BACKDROP_COV_CACHE
    cached_meta = cdir / BACKDROP_META_CACHE
    if not (cached_rgba.exists() and cached_cov.exists() and cached_meta.exists()):
        return None
    try:
        meta = json.loads(cached_meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    payload_keys = ("rgba_sha256", "cov_sha256")
    if {k: v for k, v in meta.items() if k not in payload_keys} != expected_meta:
        return None
    w, h = PICTURE_SIZE
    rgba_data, cov_data = cached_rgba.read_bytes(), cached_cov.read_bytes()
    if len(rgba_data) != w * h * 4 or len(cov_data) != w * h:
        return None
    if hashlib.sha256(rgba_data).hexdigest() != meta.get("rgba_sha256") or hashlib.sha256(
        cov_data
    ).hexdigest() != meta.get("cov_sha256"):
        return None
    return Image(w, h, rgba_data), np.frombuffer(cov_data, np.uint8).reshape(h, w).copy()


def _save_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray, meta: dict) -> None:
    import hashlib
    import json

    from dsfforza.build._fs import write_atomic

    rgba_bytes, cov_bytes = bytes(img.px), coverage.tobytes()
    full_meta = {
        **meta,
        "rgba_sha256": hashlib.sha256(rgba_bytes).hexdigest(),
        "cov_sha256": hashlib.sha256(cov_bytes).hexdigest(),
    }
    cdir.mkdir(parents=True, exist_ok=True)
    write_atomic(cdir / BACKDROP_CACHE, rgba_bytes, keep_if_locked=True)
    write_atomic(cdir / BACKDROP_COV_CACHE, cov_bytes, keep_if_locked=True)
    write_atomic(cdir / BACKDROP_META_CACHE, json.dumps(full_meta, indent=1).encode("utf-8"), keep_if_locked=True)


def _load_filled_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray) -> Image | None:
    import hashlib
    import json

    cached_filled = cdir / BACKDROP_FILLED_CACHE
    cached_meta = cdir / BACKDROP_FILLED_META_CACHE
    if not (cached_filled.exists() and cached_meta.exists()):
        return None
    try:
        meta = json.loads(cached_meta.read_text(encoding="utf-8"))
        filled_data = cached_filled.read_bytes()
    except (OSError, ValueError):
        return None
    w, h = PICTURE_SIZE
    if not isinstance(meta, dict) or len(filled_data) != w * h * 4:
        return None
    if (
        meta.get("rgba_sha256") != hashlib.sha256(bytes(img.px)).hexdigest()
        or meta.get("cov_sha256") != hashlib.sha256(coverage.tobytes()).hexdigest()
        or meta.get("filled_sha256") != hashlib.sha256(filled_data).hexdigest()
    ):
        return None
    return Image(w, h, filled_data)


def _save_filled_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray, filled: Image) -> None:
    import hashlib
    import json

    from dsfforza.build._fs import write_atomic

    filled_bytes = bytes(filled.px)
    meta = {
        "rgba_sha256": hashlib.sha256(bytes(img.px)).hexdigest(),
        "cov_sha256": hashlib.sha256(coverage.tobytes()).hexdigest(),
        "filled_sha256": hashlib.sha256(filled_bytes).hexdigest(),
    }
    try:
        cdir.mkdir(parents=True, exist_ok=True)
        write_atomic(cdir / BACKDROP_FILLED_CACHE, filled_bytes, keep_if_locked=True)
        write_atomic(cdir / BACKDROP_FILLED_META_CACHE, json.dumps(meta, indent=1).encode("utf-8"), keep_if_locked=True)
    except OSError:
        pass


def _filled_backdrop(cdir: Path, img: Image, coverage: np.ndarray, *, rebuild: bool = False) -> Image:
    if not rebuild:
        cached = _load_filled_backdrop_cache(cdir, img, coverage)
        if cached is not None:
            return cached
    filled = _apply_compositor_fill(img, coverage, PANEL)
    _save_filled_backdrop_cache(cdir, img, coverage, filled)
    return filled


def _prepare_vanilla_backdrop_inputs(
    gui: Path | None = None,
    *,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
):
    """Resolve vanilla files and compute the shared DXT5 anchor reference and glyph masks."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    if not VEHICLE_STATS_LUA.exists():
        raise FileNotFoundError(
            f"{VEHICLE_STATS_LUA} missing; run `uv run dsff game_data prepare` before backdrop recovery"
        )
    sp_path = vanilla_sp or game_paths.vanilla(None)
    fonts_path = fonts or vanilla_file("media/Fonts.fchunk")
    pics = _vanilla_picture_records(gui_path)
    if not pics:
        w, h = PICTURE_SIZE
        raise RuntimeError(f"no {w}x{h} vanilla pictures found in {gui_path}")
    if not sp_path.exists():
        raise FileNotFoundError(sp_path)

    by_pic_sids: dict[str, list[int]] = {}
    by_pic_glyph: dict[str, tuple[int, int]] = {}
    for sid, fields in sorted(vanilla_stats().items()):
        name = str(fields.get("Picture1", "")).strip('"')
        if not name:
            continue
        by_pic_sids.setdefault(name, []).append(sid)
        if fields.get("Manufacturer", "").isdigit() and fields.get("Model", "").isdigit():
            by_pic_glyph.setdefault(name, (int(fields["Manufacturer"]), int(fields["Model"])))

    makers = [by_pic_glyph.get(name, (-1, -1))[0] for name, _, _ in pics]
    ref_rgb, ref_known = _multi_maker_dxt5_ref([dds for _, dds, _ in pics], makers)
    glyph_masks, _, _ = _vanilla_glyph_masks(pics, by_pic_glyph, fonts=fonts_path)
    return gui_path, sp_path, fonts_path, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks


def vanilla_backdrop_car_keys(gui: Path | None = None) -> list[str]:
    """Ordered list of vanilla picture keys in `gui.sp` for partitioning backdrop mask fitting."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    return [name for name, _, _ in _vanilla_picture_records(gui_path)]


def vanilla_backdrop_masks_subset(
    gui: Path | None = None,
    *,
    car_keys: list[str] | tuple[str, ...] | set[str] | None = None,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
) -> dict[str, tuple[np.ndarray, float]]:
    """Compute combined `(exclusion_mask_bool_256x512, recall)` for a subset of vanilla garage
    pictures (`car_keys`; default all). Designed for worker fan-out (e.g. Web Workers) paired
    with `vanilla_backdrop_finalize` for bit-exact parity with `vanilla_backdrop_with_coverage`."""
    _gui_path, sp_path, _fonts_path, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks = (
        _prepare_vanilla_backdrop_inputs(gui, vanilla_sp=vanilla_sp, fonts=fonts)
    )
    wanted = set(car_keys) if car_keys is not None else None
    _init_backdrop_worker(sp_path, ref_rgb, ref_known)
    out: dict[str, tuple[np.ndarray, float]] = {}
    for i, (name, _, im) in enumerate(pics):
        if wanted is not None and name not in wanted:
            continue
        car_m, recall = _fit_backdrop_car((by_pic_sids.get(name, []), im, glyph_masks[i]))
        out[name] = (car_m | glyph_masks[i], recall)
    return out


def vanilla_backdrop_finalize(
    masks: dict[str, tuple[np.ndarray, float]],
    gui: Path | None = None,
    *,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
    cache_dir: Path | None = None,
    fill_unknown: bool = False,
    save_cache: bool = True,
) -> tuple[Image, np.ndarray]:
    """Recover the shared vanilla backdrop and coverage from combined per-car `(mask, recall)`
    results produced by `vanilla_backdrop_masks_subset`, optionally persisting the backdrop cache."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    sp_path = vanilla_sp or game_paths.vanilla(None)
    fonts_path = fonts or vanilla_file("media/Fonts.fchunk")
    pics = _vanilla_picture_records(gui_path)
    if not pics:
        w, h = PICTURE_SIZE
        raise RuntimeError(f"no {w}x{h} vanilla pictures found in {gui_path}")
    missing = [name for name, _, _ in pics if name not in masks]
    if missing:
        raise ValueError(f"vanilla_backdrop_finalize: missing {len(missing)} car mask(s), e.g. {missing[:3]}")
    arr = np.stack([im for _, _, im in pics])
    keep = np.array([masks[name][1] >= BACKDROP_FIT_RECALL for name, _, _ in pics], bool)
    if not keep.any():
        raise RuntimeError(f"no vanilla picture reached backdrop fit recall >= {BACKDROP_FIT_RECALL}")
    mask_arr = np.stack([np.asarray(masks[name][0], dtype=bool) for name, _, _ in pics])
    img, coverage = recover_backdrop_from_masks(arr[keep], mask_arr[keep], PANEL, fill_unknown=False)
    cdir = cache_dir if cache_dir is not None else CACHE
    if save_cache:
        expected_meta = _backdrop_cache_meta(gui_path, sp_path, fonts_path)
        _save_backdrop_cache(cdir, img, coverage, expected_meta)
    return (_filled_backdrop(cdir, img, coverage, rebuild=True) if fill_unknown else img), coverage


def vanilla_backdrop_with_coverage(
    gui: Path | None = None,
    *,
    rebuild: bool = False,
    jobs: int | None = None,
    cache_dir: Path | None = None,
    fill_unknown: bool = False,
) -> tuple[Image, np.ndarray]:
    """The shared photo strip of the 142 vanilla garage pictures and its per-pixel unmasked
    observation count (`(256, 512)` uint8, `0` where every car covers the panel).

    Masks each picture's car (3D silhouette from `dngvehicles.sp` fitted to backdrop-independent
    overhang + RGB565 non-greyscale + shadow-aware multi-maker DXT5 anchor pixels, dilated by
    `car_render.GARAGE_SHADOW` and snapped to 4 x 4 DXT5 blocks) and its `vehicles_font`
    badge/plate glyphs (snapped to 4 x 4 DXT5 blocks, with matched `CELL x CELL` cell-origin
    union fallback for alternate art), and takes the pixelwise median of every pixel with at
    least `BACKDROP_MIN_OBS` unmasked observations across cleanly fitted pictures
    (`recall >= BACKDROP_FIT_RECALL`). Unseen pixels (`coverage == 0`) remain transparent
    (`alpha = 0`) in the cached recovery (`out/cache/gui/backdrop-v3.rgba`, `backdrop-v3.cov`,
    `backdrop-v3.meta.json`); pass `fill_unknown=True` for the compositor's parameter-free
    `_harmonic_fill` continuation on those unrecoverable interior pixels."""
    import os

    from dsfforza.build import jobpool

    gui = gui or vanilla_file("Install/gui.sp")
    if not gui.exists():
        raise FileNotFoundError(gui)
    if not VEHICLE_STATS_LUA.exists():
        raise FileNotFoundError(
            f"{VEHICLE_STATS_LUA} missing; run `uv run dsff game_data prepare` before backdrop recovery"
        )
    vanilla_sp = game_paths.vanilla(None)
    fonts = vanilla_file("media/Fonts.fchunk")
    cdir = cache_dir if cache_dir is not None else CACHE
    expected_meta = _backdrop_cache_meta(gui, vanilla_sp, fonts)
    if not rebuild:
        cached = _load_backdrop_cache(cdir, expected_meta)
        if cached is not None:
            img, cov = cached
            return (_filled_backdrop(cdir, img, cov) if fill_unknown else img), cov

    gui, vanilla_sp, fonts, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks = _prepare_vanilla_backdrop_inputs(
        gui, vanilla_sp=vanilla_sp, fonts=fonts
    )

    tasks = [(by_pic_sids.get(name, []), im, glyph_masks[i]) for i, (name, _, im) in enumerate(pics)]
    n_jobs = min(8, os.cpu_count() or 1) if jobs is None else max(1, jobs)
    if n_jobs > 1 and len(tasks) > 1:
        with jobpool.executor(
            n_jobs,
            "gui_assets",
            300_000_000,
            initializer=_init_backdrop_worker,
            initargs=(vanilla_sp, ref_rgb, ref_known),
        ) as ex:
            fitted = list(ex.map(_fit_backdrop_car, tasks))
    else:
        with jobpool.acquire("gui_assets", 300_000_000):
            _init_backdrop_worker(vanilla_sp, ref_rgb, ref_known)
            fitted = [_fit_backdrop_car(t) for t in tasks]

    arr = np.stack([im for _, _, im in pics])
    keep = np.array([rec >= BACKDROP_FIT_RECALL for _, rec in fitted], bool)
    if not keep.any():
        raise RuntimeError(f"no vanilla picture reached backdrop fit recall >= {BACKDROP_FIT_RECALL}")
    masks = np.stack([car_m | glyph_masks[i] for i, (car_m, _) in enumerate(fitted)])
    img, coverage = recover_backdrop_from_masks(arr[keep], masks[keep], PANEL, fill_unknown=False)
    _save_backdrop_cache(cdir, img, coverage, expected_meta)
    return (_filled_backdrop(cdir, img, coverage, rebuild=True) if fill_unknown else img), coverage


def vanilla_backdrop(gui: Path | None = None, *, rebuild: bool = False, jobs: int | None = None) -> Image:
    """The shared photo strip of the 142 vanilla garage pictures for card compositing (fills
    strictly unseen `coverage == 0` interior pixels; see `vanilla_backdrop_with_coverage`)."""
    return vanilla_backdrop_with_coverage(gui, rebuild=rebuild, jobs=jobs, fill_unknown=True)[0]
