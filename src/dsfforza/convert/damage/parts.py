"""Forza's own parts along real shut lines: connected components, their stats and spans."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from dsfforza.convert.damage.core import DOORS

# --- Forza parts along real shut lines ------------------------------------------------
#
# Forza's `body` section is one surface, but its mesh is cut along the real shut
# lines: the vertices at a door's or wing's edge are not shared with the panel
# next to it (the M5's front and rear doors, wings and rear quarters are each a
# component of triangles joined through shared vertex indices; the S5S Raptor's
# door too, while its wings, sills and rear quarters are one shell). The panel
# vote follows the host's layout, so a door patch spilled over those edges and
# had to be held shut (DamagePlan.bound). A door or wing whose triangles are
# mostly whole components that voted for it takes exactly those components: its
# border is then the Forza shut line, and it can swing like vanilla.

SWINGS = DOORS + (33, 34)  # roles that swing on vanilla cars (doors, front wings)
PART_SHARE = 0.6  # share of a component's area its panel vote needs to take it whole
PART_MIN_AREA = 0.15  # m2 of whole components a door or wing needs to be a Forza part


def part_components(keys: list) -> list[int]:
    """Component id per triangle: triangles joined through shared vertex keys."""
    n = len(keys)
    parent = list(range(n))
    first: dict = {}
    first_get = first.get

    for t, ks in enumerate(keys):
        for k in ks:
            m = first_get(k)
            if m is None:
                first[k] = t
            elif m != t:
                a = t
                while parent[a] != a:
                    parent[a] = parent[parent[a]]
                    a = parent[a]
                b = m
                while parent[b] != b:
                    parent[b] = parent[parent[b]]
                    b = parent[b]
                if a != b:
                    parent[a] = b

    ids: dict[int, int] = {}
    out: list[int] = [0] * n
    for t in range(n):
        r = t
        while parent[r] != r:
            parent[r] = parent[parent[r]]
            r = parent[r]
        cid = ids.get(r)
        if cid is None:
            cid = len(ids)
            ids[r] = cid
        out[t] = cid
    return out


def _component_votes(labels, areas, comps) -> dict:
    votes = defaultdict(Counter)
    for lab, area, c in zip(labels, areas, comps):
        votes[c][lab] += area
    return votes


def _component_votes_matrix(labels, areas, comps):
    """Fast bincount component-label area matrix when dense and small, else None."""
    import numpy as np

    n = len(labels)
    if not n:
        return [], np.empty((0, 0), dtype=np.float64), np.empty(0, dtype=np.intp), np.empty(0, dtype=np.intp)
    lab_list: list = []
    lab_id: dict = {}
    lids = np.empty(n, dtype=np.intp)
    for i, lab in enumerate(labels):
        lid = lab_id.get(lab)
        if lid is None:
            lid = len(lab_list)
            lab_id[lab] = lid
            lab_list.append(lab)
        lids[i] = lid
    n_labs = len(lab_list)
    comps_arr = np.asarray(comps, dtype=np.intp)
    n_comps = int(comps_arr.max()) + 1
    if n_comps * n_labs > 500_000:
        return None
    areas_arr = np.asarray(areas, dtype=np.float64)
    mat = np.bincount(comps_arr * n_labs + lids, weights=areas_arr, minlength=n_comps * n_labs).reshape(n_comps, n_labs)
    return lab_list, mat, comps_arr, lids


def part_stats(labels, areas, comps, swings) -> tuple[Counter, Counter]:
    """Per swinging panel: area of whole components it wins with PART_SHARE,
    and area labelled with it."""
    if not labels or not swings:
        return Counter(), Counter()
    fast = _component_votes_matrix(labels, areas, comps)
    if fast is not None:
        import numpy as np

        lab_list, mat, _comps_arr, _lids = fast
        tot_per_lab = mat.sum(axis=0)
        # Guard borderline 0.6 shares or exact float64 ties via exact fallback.
        win_col = np.argmax(mat, axis=1)
        win_w = mat[np.arange(len(mat), dtype=np.intp), win_col]
        comp_tot = mat.sum(axis=1)
        non_empty = comp_tot > 0.0
        ties = (mat == win_w[:, None]).sum(axis=1) > 1
        border = np.abs(win_w - PART_SHARE * comp_tot) <= 1e-12 * np.maximum(comp_tot, 1.0)
        if not (non_empty & (ties | border)).any():
            total = Counter()
            for lid, lab in enumerate(lab_list):
                if lab in swings:
                    # Exact sequential sum over labels == lab matching Python loop.
                    total[lab] = float(tot_per_lab[lid])
            clean = Counter()
            sw_mask = np.fromiter((lab in swings for lab in lab_list), dtype=bool, count=len(lab_list))
            ok = non_empty & sw_mask[win_col] & (win_w >= PART_SHARE * comp_tot)
            for c in np.flatnonzero(ok).tolist():
                clean[lab_list[int(win_col[c])]] += float(comp_tot[c])
            return clean, total
    clean, total = Counter(), Counter()
    for lab, area in zip(labels, areas):
        if lab in swings:
            total[lab] += area
    for votes in _component_votes(labels, areas, comps).values():
        win, w = votes.most_common(1)[0]
        if win in swings and w >= PART_SHARE * sum(votes.values()):
            clean[win] += sum(votes.values())
    return clean, total


def part_relabel(labels, areas, comps, parts: set, fallback) -> list:
    """Panels in `parts` keep exactly the components they win with PART_SHARE;
    their other triangles take the best other panel of their component (or
    `fallback`), and a component won by another panel takes that one whole."""
    if not parts or not labels:
        return list(labels)
    fast = _component_votes_matrix(labels, areas, comps)
    if fast is not None:
        import numpy as np

        lab_list, mat, comps_arr, lids = fast
        n_comps, n_labs = mat.shape
        win_col = np.argmax(mat, axis=1)
        win_w = mat[np.arange(n_comps, dtype=np.intp), win_col]
        comp_tot = mat.sum(axis=1)
        non_empty = comp_tot > 0.0
        ties = (mat == win_w[:, None]).sum(axis=1) > 1
        border = np.abs(win_w - PART_SHARE * comp_tot) <= 1e-12 * np.maximum(comp_tot, 1.0)
        part_cols = np.fromiter((lab in parts for lab in lab_list), dtype=bool, count=n_labs)
        non_part_cols = ~part_cols
        # Check exact ties among non-part labels on components that might need `other`.
        if not (non_empty & (ties | border)).any():
            has_part = (mat[:, part_cols] > 0.0).any(axis=1) if part_cols.any() else np.zeros(n_comps, dtype=bool)
            is_whole = non_empty & (win_w >= PART_SHARE * comp_tot) & (part_cols[win_col] | has_part)
            need_other = non_empty & ~is_whole & has_part
            other_tie = False
            other_col = np.full(n_comps, -1, dtype=np.intp)
            if need_other.any() and non_part_cols.any():
                sub_m = np.where(non_part_cols[None, :], mat[need_other], -1.0)
                oc = np.argmax(sub_m, axis=1)
                ow = sub_m[np.arange(len(sub_m), dtype=np.intp), oc]
                if ((sub_m == ow[:, None]).sum(axis=1) > 1).any():
                    other_tie = True
                else:
                    other_col[need_other] = np.where(ow > 0.0, oc, -1)
            if not other_tie:
                # Build output list directly via label lookup table.
                fb_idx = len(lab_list)
                ext_labs = [*lab_list, fallback]
                out_ids = np.where(
                    is_whole[comps_arr],
                    win_col[comps_arr],
                    np.where(part_cols[lids], np.where(other_col[comps_arr] >= 0, other_col[comps_arr], fb_idx), lids),
                )
                return [ext_labs[i] for i in out_ids.tolist()]
    votes = _component_votes(labels, areas, comps)
    whole, other = {}, {}
    for c, v in votes.items():
        win, w = v.most_common(1)[0]
        if w >= PART_SHARE * sum(v.values()) and (win in parts or any(lab in parts for lab in v)):
            whole[c] = win
        else:
            others = [lab for lab, _ in v.most_common() if lab not in parts]
            other[c] = others[0] if others else fallback
    return [whole[c] if c in whole else other[c] if lab in parts else lab for lab, c in zip(labels, comps)]


def surface_edges(keys) -> list[tuple[int, int, tuple, tuple]]:
    """Manifold edges (shared by exactly 2 triangles) as (t, u, pk_a, pk_b) in `keys` order."""
    owners: dict = {}
    for t, (vk, pk) in enumerate(keys):
        v0, v1, v2 = vk[0], vk[1], vk[2]
        p0, p1, p2 = pk[0], pk[1], pk[2]
        for va, vb, pa, pb in ((v0, v1, p0, p1), (v1, v2, p1, p2), (v2, v0, p2, p0)):
            e = (va, vb) if va <= vb else (vb, va)
            prev = owners.get(e)
            if prev is None:
                if e not in owners:
                    owners[e] = (t, pa, pb)
            elif len(prev) == 3:
                owners[e] = (prev[0], t, prev[1], prev[2])
            else:
                owners[e] = None
    return [v for v in owners.values() if v is not None and len(v) == 4]


def part_components_arrays(tri_vids, n_verts: int) -> list[int]:
    """Array-native part_components for (T, 3) dense int vertex ids in 0..n_verts-1."""
    n = len(tri_vids)
    if not n:
        return []
    from dsfforza import _accel

    fast = _accel.part_components(tri_vids, n_verts)
    if fast is not None:
        return fast.tolist()
    parent = list(range(n))
    first = [-1] * n_verts
    for t, (v0, v1, v2) in enumerate(
        zip(tri_vids[:, 0].tolist(), tri_vids[:, 1].tolist(), tri_vids[:, 2].tolist(), strict=True)
    ):
        for k in (v0, v1, v2):
            m = first[k]
            if m < 0:
                first[k] = t
            elif m != t:
                a = t
                while parent[a] != a:
                    parent[a] = parent[parent[a]]
                    a = parent[a]
                b = m
                while parent[b] != b:
                    parent[b] = parent[parent[b]]
                    b = parent[b]
                if a != b:
                    parent[a] = b
    ids: dict[int, int] = {}
    out: list[int] = [0] * n
    for t in range(n):
        r = t
        while parent[r] != r:
            parent[r] = parent[parent[r]]
            r = parent[r]
        cid = ids.get(r)
        if cid is None:
            cid = len(ids)
            ids[r] = cid
        out[t] = cid
    return out


def surface_edges_arrays(tri_vids, q2000_verts):
    """Array-native surface_edges: returns (t0_list, t1_list, dist_m_list) for manifold edges."""
    import numpy as np

    n = len(tri_vids)
    if not n:
        return [], [], []
    va = np.empty(n * 3, dtype=np.int64)
    vb = np.empty(n * 3, dtype=np.int64)
    va[0::3], vb[0::3] = tri_vids[:, 0], tri_vids[:, 1]
    va[1::3], vb[1::3] = tri_vids[:, 1], tri_vids[:, 2]
    va[2::3], vb[2::3] = tri_vids[:, 2], tri_vids[:, 0]
    lo = np.minimum(va, vb)
    hi = np.maximum(va, vb)
    codes = (lo << np.int64(32)) | hi
    order = np.argsort(codes, kind="stable")
    s_codes = codes[order]
    m = len(s_codes)
    # Find runs of exact length 2.
    diff_prev = np.empty(m, dtype=bool)
    diff_prev[0] = True
    diff_prev[1:] = s_codes[1:] != s_codes[:-1]
    starts = np.flatnonzero(diff_prev)
    ends = np.empty_like(starts)
    ends[:-1] = starts[1:]
    ends[-1] = m
    pair_runs = starts[(ends - starts) == 2]
    if not len(pair_runs):
        return [], [], []
    o0 = order[pair_runs]
    o1 = order[pair_runs + 1]
    # Order pairs by first appearance (same as dict insertion order).
    p_ord = np.argsort(o0)
    o0 = o0[p_ord]
    o1 = o1[p_ord]
    t0 = o0 // 3
    t1 = o1 // 3
    diff_q = (q2000_verts[va[o0]] - q2000_verts[vb[o0]]).astype(np.float64)
    dist = np.sqrt((diff_q * diff_q).sum(axis=1)) / 2000.0
    return t0.tolist(), t1.tolist(), dist.tolist()


def tear_length_arrays(labels, edges_arr, swings) -> float:
    """tear_length over surface_edges_arrays output."""
    t0_l, t1_l, dist_l = edges_arr
    total = 0.0
    for t, u, d in zip(t0_l, t1_l, dist_l, strict=True):
        lt, lu = labels[t], labels[u]
        if lt != lu and (lt in swings or lu in swings):
            total += d
    return total


def tear_length(labels, keys, swings, *, edges: list | None = None) -> float:
    """Length (m) of edges inside one Forza surface (two triangles sharing both
    vertices of the edge) whose two sides are on different panels, one of them
    in `swings`: where a swinging door or wing would tear the surface open.
    keys: per triangle (vertex keys, position keys at 1/2000 m)."""
    if edges is None:
        edges = surface_edges(keys)
    total = 0.0
    for t, u, p, q in edges:
        lt, lu = labels[t], labels[u]
        if lt != lu and (lt in swings or lu in swings):
            total += math.dist(p, q) / 2000
    return total


PART_MARGIN = 0.05  # m; along z, beyond a part's largest component, that still belongs to it


def part_spans(items, parts: set) -> dict:
    """Part -> (z min, z max, side): the length and side (sign of x) of its
    largest component. items: (tris (sub id, index, centroid) or ndarray (N,3),
    areas, components, labels) per section."""
    if not parts:
        return {}
    import numpy as np

    best = {}
    for n, (_tris, areas, comps, labels) in enumerate(items):
        if not labels:
            continue
        p_list = sorted(parts)
        p_map = {lab: idx for idx, lab in enumerate(p_list)}
        n_p = len(p_list)
        comps_arr = np.asarray(comps, dtype=np.intp)
        n_c = int(comps_arr.max()) + 1
        pids = np.fromiter((p_map.get(lab, -1) for lab in labels), dtype=np.intp, count=len(labels))
        hit = np.flatnonzero(pids >= 0)
        if not len(hit):
            continue
        if n_p * n_c <= 500_000:
            areas_arr = np.asarray(areas, dtype=np.float64)
            sums = np.bincount(pids[hit] * n_c + comps_arr[hit], weights=areas_arr[hit], minlength=n_p * n_c).reshape(
                n_p, n_c
            )
            for pi, lab in enumerate(p_list):
                row = sums[pi]
                c_best = int(np.argmax(row))
                area = float(row[c_best])
                if area > best.get(lab, (0, None))[0]:
                    best[lab] = (area, (n, c_best))
        else:
            size = Counter()
            for lab, area, c in zip(labels, areas, comps):
                if lab in parts:
                    size[(lab, n, c)] += area
            for (lab, _, c), area in size.items():
                if area > best.get(lab, (0, None))[0]:
                    best[lab] = (area, (n, c))
    span = {}
    for lab, (_, (n, c)) in best.items():
        tris, _, comps, _ = items[n]
        if isinstance(tris, tuple) and len(tris) == 3 and tris[0] == "arr":
            cents = tris[2]
            idxs = np.flatnonzero(np.asarray(comps, dtype=np.intp) == c)
            pts_arr = cents[idxs]
            side = 1.0 if float(pts_arr[:, 0].sum()) >= 0 else -1.0
            span[lab] = (
                float(pts_arr[:, 2].min()),
                float(pts_arr[:, 2].max()),
                side,
                float(np.abs(pts_arr[:, 0]).min()),
                float(pts_arr[:, 1].min()),
                float(pts_arr[:, 1].max()),
            )
        else:
            pts = [t[2] for t, cc in zip(tris, comps) if cc == c]
            side = 1.0 if sum(p[0] for p in pts) >= 0 else -1.0
            span[lab] = (
                min(p[2] for p in pts),
                max(p[2] for p in pts),
                side,
                min(abs(p[0]) for p in pts),
                min(p[1] for p in pts),
                max(p[1] for p in pts),
            )
    return span


def within_span(c, span) -> bool:
    return span[0] - PART_MARGIN <= c[2] <= span[1] + PART_MARGIN and c[0] * span[2] > 0


CARD_DEPTH = 0.2  # m; inward of a door's skin that its door card (Forza `interior` triangles) may sit


def in_door_card(c, normal, span) -> bool:
    """Is an interior triangle (centroid c) the door card of the door with this
    span: within its length and height, on its side, at most CARD_DEPTH inward
    of its skin, facing into the cabin."""
    return (
        span[0] <= c[2] <= span[1]
        and c[0] * span[2] > 0
        and abs(c[0]) >= span[3] - CARD_DEPTH
        and span[4] - PART_MARGIN <= c[1] <= span[5] + PART_MARGIN
        and normal is not None
        and normal[0] * span[2] < -0.3
    )


def part_trim(tris, areas, comps, labels, span: dict, fallback) -> list:
    """Components on a part that lie mostly (by area) outside its span go to `fallback`."""
    if not span or not labels:
        return list(labels)
    if isinstance(tris, tuple) and len(tris) == 3 and tris[0] == "arr":
        import numpy as np

        cents = tris[2]
        sp_keys = list(span)
        sp_map = {lab: i for i, lab in enumerate(sp_keys)}
        n_sp = len(sp_keys)
        sids = np.fromiter((sp_map.get(lab, -1) for lab in labels), dtype=np.intp, count=len(labels))
        hit = np.flatnonzero(sids >= 0)
        if not len(hit):
            return list(labels)
        comps_arr = np.asarray(comps, dtype=np.intp)
        n_c = int(comps_arr.max()) + 1
        if n_sp * n_c <= 500_000:
            areas_arr = np.asarray(areas, dtype=np.float64)
            sp_lo = np.fromiter((span[k][0] - PART_MARGIN for k in sp_keys), dtype=np.float64, count=n_sp)
            sp_hi = np.fromiter((span[k][1] + PART_MARGIN for k in sp_keys), dtype=np.float64, count=n_sp)
            sp_side = np.fromiter((span[k][2] for k in sp_keys), dtype=np.float64, count=n_sp)
            sh = sids[hit]
            ch = comps_arr[hit]
            ah = areas_arr[hit]
            z_h = cents[hit, 2]
            x_h = cents[hit, 0]
            in_m = (z_h >= sp_lo[sh]) & (z_h <= sp_hi[sh]) & (x_h * sp_side[sh] > 0.0)
            flat_k = sh * n_c + ch
            tot_a = np.bincount(flat_k, weights=ah, minlength=n_sp * n_c)
            in_a = np.bincount(flat_k, weights=np.where(in_m, ah, 0.0), minlength=n_sp * n_c)
            drop_mask = (tot_a > 0.0) & (in_a < PART_SHARE * tot_a)
            if not drop_mask.any():
                return list(labels)
            out = list(labels)
            for idx_i in hit[drop_mask[flat_k]].tolist():
                out[idx_i] = fallback
            return out
    inside, total = Counter(), Counter()
    if isinstance(tris, tuple) and len(tris) == 3 and tris[0] == "arr":
        cents = tris[2]
        cx = cents[:, 0].tolist()
        cz = cents[:, 2].tolist()
        for x, z, lab, area, c in zip(cx, cz, labels, areas, comps, strict=True):
            sp = span.get(lab)
            if sp is not None:
                total[(lab, c)] += area
                if sp[0] - PART_MARGIN <= z <= sp[1] + PART_MARGIN and x * sp[2] > 0:
                    inside[(lab, c)] += area
    else:
        for t, lab, area, c in zip(tris, labels, areas, comps):
            if lab in span:
                total[(lab, c)] += area
                inside[(lab, c)] += area if within_span(t[2], span[lab]) else 0.0
    drop = {k for k in total if inside[k] < PART_SHARE * total[k]}
    return [fallback if (lab, c) in drop else lab for lab, c in zip(labels, comps)]
