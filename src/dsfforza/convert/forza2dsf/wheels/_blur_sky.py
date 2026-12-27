"""Bake the lit rim rings into the speed-blur disc."""

from __future__ import annotations

import numpy as np

from dsfforza.formats import carbin

from ._blur import face_raster
from ._materials import is_blur_disc, is_rotor, wheel_role


def wheel_blur_skies(sections, lod: int, skies_at, drawn, albedo=None, *, sections_at=None) -> dict:
    """{(id(pool), index): s0.w} for the blur disc's vertices at `lod` (wheel_blur_section,
    among `sections`): the baked sky of the rim the disc stands for, ring by ring
    (research/forza-lamps-blur-re.md 2.4; #407).

    The disc and the rim draw with the same light function (GPCH 120 and 124, the Lights and
    Chassis programs: research/wheels.md, "What the engine does with s0.w"), which is affine
    in the vertex's sky `ao`: `L(ao) = amb x ao + dir x (1 + k (ao - 1))`. Round a ring of
    radius r the spinning rim shows mean(L(ao) x albedo) = L(S(r) / M(r)) x M(r), with
    M(r) = mean(albedo) and S(r) = mean(ao x albedo) (luminance; gaps draw nothing), and the
    disc's texels give it M(r) (dsf_materials.wheel_blur_ramp). So the disc's sky at r is
    S(r) / M(r), the rim's sky weighted by the luminance it is drawn with there. The disc
    interpolates its vertex skies linearly between its rings, so they are the values whose
    interpolation brings ao(r) x M(r) closest to S(r) over the disc's area (least squares on
    dsf_materials.WHEEL_BLUR_RINGS rings out to the disc's edge), kept within the range of the
    rim's own skies.

    The rim is the front-most surface along the axle (face_raster) among the subsections
    `drawn(section, sub)` accepts at that LOD, the tyre and the disc left out (the brake rotor
    counts where it is among the sections). A disc LOD without a sharp rim (`always`) stands
    for the rim of the finest LOD that has one, as its texels do; when `sections_at(source)` is
    given, that source LOD's sections (including its axle-specific brake rotor) supply the rim
    geometry independently of the destination LOD's drawn sections.

    skies_at(lod) -> {(id(pool), index): s0.w} of that LOD's wheel vertices (wheel_skies);
    albedo(section, sub) -> colours(triangle index, barycentric weights (k, 3)) -> linear RGB
    (k, 3), or None where it isn't known (then, as on a rim drawn all black, every covered
    sample weighs alike). A disc nothing covers draws black texels; its sky is 0."""
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_ANGLES, WHEEL_BLUR_RINGS

    out: dict = {}
    for disc_section in sections:
        for sub in disc_section.subsections:
            if sub.lod != lod or not is_blur_disc(sub):
                continue
            source = lod
            if getattr(sub, "always", False):
                rims = [d.lod for d in disc_section.subsections if is_blur_disc(d) and not getattr(d, "always", False)]
                source = min(rims, default=lod)
            src_sections = sections if source == lod or sections_at is None else sections_at(source)
            pool = disc_section.vertices_for(sub)
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            ids_arr = np.unique(t_arr)
            ids = ids_arr.tolist()
            yz = carbin.pool_arrays(pool)[0][ids_arr, 1:]
            centre = yz.mean(0)  # the dish is rings of evenly spaced vertices round the axle
            radius = np.hypot(yz[:, 0] - centre[0], yz[:, 1] - centre[1])
            knots, ring_of = np.unique(np.round(radius, 9), return_inverse=True)
            rr = (np.arange(WHEEL_BLUR_RINGS) + 0.5) / WHEEL_BLUR_RINGS * knots[-1]
            mean, lit, sky_range = _rim_rings(
                src_sections, source, skies_at, drawn, albedo, centre, rr, WHEEL_BLUR_ANGLES
            )
            values = _knot_skies(knots, rr, mean, lit, sky_range)
            for i, k in zip(ids, ring_of.reshape(-1), strict=True):
                out[(id(pool), i)] = round(float(values[k]), 4)
    return out


def _eval_sub_luma(fn, ks: np.ndarray, pos: np.ndarray, w_flat: np.ndarray, lum_flat: np.ndarray, luma: np.ndarray):
    batch_fn = getattr(fn, "batch", None)
    if batch_fn is not None:
        lum_flat[pos] = np.asarray(batch_fn(ks, w_flat[pos]), dtype=np.float64) @ luma
        return
    order = np.argsort(ks, kind="mergesort")
    s_ks = ks[order]
    s_pos = pos[order]
    cuts = np.flatnonzero(s_ks[1:] != s_ks[:-1]) + 1
    starts = np.empty(len(cuts) + 1, dtype=np.intp)
    starts[0] = 0
    starts[1:] = cuts
    stops = np.empty(len(cuts) + 1, dtype=np.intp)
    stops[:-1] = cuts
    stops[-1] = len(s_ks)
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        p_slice = s_pos[a:b]
        lum_flat[p_slice] = np.asarray(fn(int(s_ks[a]), w_flat[p_slice]), dtype=np.float64) @ luma


_rim_rings_cache: dict = {}


def _remap_sky_evaluator(fn, keep: np.ndarray):
    if fn is None:
        return None
    batch_fn = getattr(fn, "batch", None)

    def wrapped(k, wts):
        return fn(int(keep[k]), wts)

    if batch_fn is not None:

        def wrapped_batch(ks, wts):
            return batch_fn(keep[ks], wts)

        wrapped.batch = wrapped_batch
    return wrapped


def _rim_rings_collect(drawn_subs, skies, albedo):
    raw_items = []
    known = albedo is not None
    for section, sub in drawn_subs:
        pool = section.vertices_for(sub)
        fn = albedo(section, sub) if known else None
        known = known and fn is not None
        t_arr = carbin.sub_tri_array(sub)
        if not len(t_arr):
            continue
        pos = carbin.pool_arrays(pool)[0]
        pool_id = id(pool)
        skies_get = skies.get
        pool_sky = np.full(len(pos), np.nan, dtype=np.float64)
        for i in np.unique(t_arr).tolist():
            val = skies_get((pool_id, i))
            if val is not None:
                pool_sky[i] = val
        raw_items.append((pos[t_arr], pool_sky[t_arr], fn))
    if not raw_items:
        return None, None, [], False
    # Backface-cull rear-facing rim geometry (inner_rim backs) when viewing the face from -x,
    # matching _blur_rim_normal_profile and dsf_materials._wheel_blur_ramp (#974 Part B).
    cull_front = False
    for tri_pos, _, _ in raw_items:
        fn_x = (tri_pos[:, 1, 1] - tri_pos[:, 0, 1]) * (tri_pos[:, 2, 2] - tri_pos[:, 0, 2]) - (
            tri_pos[:, 1, 2] - tri_pos[:, 0, 2]
        ) * (tri_pos[:, 2, 1] - tri_pos[:, 0, 1])
        if (fn_x < 0.0).any():
            cull_front = True
            break
    tri_chunks, sky_chunks, sub_spans = [], [], []
    total_tris = 0
    for tri_pos, tri_sky, fn in raw_items:
        if cull_front:
            fn_x = (tri_pos[:, 1, 1] - tri_pos[:, 0, 1]) * (tri_pos[:, 2, 2] - tri_pos[:, 0, 2]) - (
                tri_pos[:, 1, 2] - tri_pos[:, 0, 2]
            ) * (tri_pos[:, 2, 1] - tri_pos[:, 0, 1])
            keep = np.flatnonzero(fn_x < 0.0)
            if not len(keep):
                continue
            tri_pos = tri_pos[keep]
            tri_sky = tri_sky[keep]
            fn = _remap_sky_evaluator(fn, keep)
        tri_chunks.append(tri_pos)
        sky_chunks.append(tri_sky)
        start_tri = total_tris
        total_tris += len(tri_pos)
        sub_spans.append((start_tri, total_tris, fn))
    if not total_tris:
        return None, None, [], False
    return np.concatenate(tri_chunks, axis=0), np.concatenate(sky_chunks, axis=0), sub_spans, known


def _rim_rings(sections, lod: int, skies_at, drawn, albedo, centre, radii, angles: int):
    """(M, S, (lowest, highest) sky) of the rim on each ring of `radii` (wheel_blur_skies): M the
    mean luminance it is drawn with, S the mean of sky x luminance (gaps 0); by coverage (1 where
    covered) when the albedo isn't known or is black wherever the rim is. Excludes brake rotors
    (which draw behind the transparent blur disc) and back-facing rim backs. None without a rim."""
    from dsfforza.convert.dsf_materials import _LUMA

    drawn_subs = [
        (section, sub)
        for section in sections
        for sub in section.subsections
        if sub.lod == lod
        and not is_blur_disc(sub)
        and not is_rotor(sub)
        and wheel_role(sub.material) != "tyre"
        and drawn(section, sub)
    ]
    if not drawn_subs:
        return None, None, None
    skies = skies_at(lod)
    albedo_owner = getattr(albedo, "__self__", albedo)
    albedo_func = getattr(albedo, "__func__", None)
    r_arr = np.asarray(radii, dtype=np.float64)
    cache_key = (
        tuple((id(sec), id(sub)) for sec, sub in drawn_subs),
        id(skies),
        id(albedo_owner),
        id(albedo_func),
        float(centre[0]),
        float(centre[1]),
        r_arr.tobytes(),
        int(angles),
    )
    hit = _rim_rings_cache.get(cache_key)
    if (
        hit is not None
        and hit[1] is skies
        and hit[2] is albedo_owner
        and all(a is b and c is d for (a, c), (b, d) in zip(hit[0], drawn_subs, strict=True))
    ):
        return hit[3]

    tris, sky, sub_spans, known = _rim_rings_collect(drawn_subs, skies, albedo)
    if tris is None:
        return None, None, None
    index, w = face_raster(tris, centre, r_arr, angles)
    covered = index >= 0
    ao = (w * sky[np.where(covered, index, 0)]).sum(-1)
    covered &= np.isfinite(ao)
    if not covered.any():
        result = (None, None, None)
    else:
        ao = np.where(covered, ao, 0.0)
        weight = covered.astype(np.float64)
        if known:
            lum = np.zeros(index.shape)
            flat_cov = np.flatnonzero(covered)
            cov_tris = index.ravel()[flat_cov]
            w_flat = w.reshape(-1, 3)
            lum_flat = lum.ravel()
            for start_tri, stop_tri, fn in sub_spans:
                mask_sub = (cov_tris >= start_tri) & (cov_tris < stop_tri)
                if mask_sub.any():
                    _eval_sub_luma(fn, cov_tris[mask_sub] - start_tri, flat_cov[mask_sub], w_flat, lum_flat, _LUMA)
            lum = np.where(covered, np.nan_to_num(np.maximum(lum, 0.0)), 0.0)
            if lum.any():
                weight = lum
        result = (weight.mean(1), (weight * ao).mean(1), (float(ao[covered].min()), float(ao[covered].max())))
    if len(_rim_rings_cache) > 32:
        _rim_rings_cache.clear()
    _rim_rings_cache[cache_key] = (list(drawn_subs), skies, albedo_owner, result)
    return result


def _knot_skies(knots, rr, mean, lit, sky_range) -> np.ndarray:
    """The disc's sky at its ring radii `knots` (wheel_blur_skies), linear between them: the least
    squares fit to the rim's weighted sky lit(r) / mean(r) on the rings `rr`, each ring weighted by
    the light it carries (its area x mean(r)). The interpolation reproduces a constant, so before
    clipping to `sky_range` the normal equations summed over the knots conserve the rim's total
    ambient light exactly over the whole disc, and match the radial profile as closely as the
    disc's rings can."""
    if mean is None or knots[-1] <= 0:
        return np.zeros(len(knots))
    basis = np.stack([np.interp(rr, knots, np.eye(len(knots))[j]) for j in range(len(knots))], 1)
    weight = rr * mean  # a ring's area is 2 pi r dr
    on = weight > 0
    values = np.zeros(len(knots))
    root = np.sqrt(weight[on])
    a = basis[on] * root[:, None]
    # Require non-trivial hat-basis support (> 1e-5) so rounding noise (~1e-16..5e-10 when a knot
    # sits at rr[-1] or after np.round(radius, 9)) never yields a rank-deficient lstsq column that
    # collapses the outer lip sky to sky_range[0].
    seen = basis[on].max(0) > 1e-5
    if seen.any():
        values[seen] = np.linalg.lstsq(a[:, seen], lit[on] / mean[on] * root, rcond=None)[0]
        values = np.interp(knots, knots[seen], values[seen])  # a ring nothing lights: its neighbours'
    return np.clip(values, *sky_range)
