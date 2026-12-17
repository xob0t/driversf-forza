"""Regression tests for 32-bit NumPy (`np.intp == np.int32`, wasm32/Pyodide) cleanliness
(Part of #621).

On wasm32, `np.intp` is `int32` and NumPy's safe-casting rule rejects `int64` arrays in
`np.repeat(..., repeats)` and `ufunc.reduceat(..., indices)` with TypeError. These tests
simulate 32-bit `np.intp` on 64-bit hosts so any regression is caught in offline CI.

    uv run python -m tests wasm32_intp
"""

from __future__ import annotations

import contextlib
import os
from unittest import mock

import numpy as np

from dsfforza import _accel
from dsfforza.convert import _geom, dash_scene, dsf_materials, glass, plates
from dsfforza.convert.damage import core as dmg_core
from dsfforza.convert.damage import exposed as dmg_exposed
from dsfforza.convert.damage import uv as dmg_uv
from dsfforza.game import car_render


@contextlib.contextmanager
def _strict_wasm32_numpy():
    """Simulate wasm32 32-bit `np.intp`: disable native x64 `_accel`, set `np.intp = np.int32`,
    cast `bincount` / `searchsorted` / `flatnonzero` / `nonzero` index outputs to `int32`, and
    reject any `int64` / `uint32` / `uint64` array passed to `np.repeat` or `ufunc.reduceat`."""
    orig_repeat = np.repeat
    orig_bincount = np.bincount
    orig_searchsorted = np.searchsorted
    orig_flatnonzero = np.flatnonzero
    orig_nonzero = np.nonzero

    def _check_intp(arg, name: str) -> None:
        arr = np.asarray(arg)
        if arr.ndim > 0 and arr.dtype in (np.int64, np.uint32, np.uint64):
            raise TypeError(
                f"Cannot cast array data from dtype('{arr.dtype}') to dtype('int32') "
                f"according to the rule 'safe' ({name})"
            )

    def strict_repeat(a, repeats, axis=None):
        _check_intp(repeats, "np.repeat")
        return orig_repeat(a, repeats, axis=axis)

    def strict_bincount(x, weights=None, minlength=0):
        out = orig_bincount(x, weights=weights, minlength=minlength)
        return out.astype(np.int32) if weights is None else out

    def strict_searchsorted(a, v, side="left", sorter=None):
        out = orig_searchsorted(a, v, side=side, sorter=sorter)
        return out.astype(np.int32) if isinstance(out, np.ndarray) else out

    def strict_flatnonzero(a):
        return orig_flatnonzero(a).astype(np.int32)

    def strict_nonzero(a):
        return tuple(x.astype(np.int32) for x in orig_nonzero(a))

    class _StrictUfunc:
        def __init__(self, ufunc, name: str):
            self._ufunc = ufunc
            self._name = name

        def __call__(self, *args, **kwargs):
            return self._ufunc(*args, **kwargs)

        def __getattr__(self, attr: str):
            return getattr(self._ufunc, attr)

        def reduceat(self, array, indices, *args, **kwargs):
            _check_intp(indices, f"np.{self._name}.reduceat")
            return self._ufunc.reduceat(array, indices, *args, **kwargs)

    with (
        mock.patch.dict(os.environ, {"DSFFORZA_NO_ACCEL": "1"}),
        mock.patch.object(np, "intp", np.int32),
        mock.patch.object(np, "repeat", strict_repeat),
        mock.patch.object(np, "bincount", strict_bincount),
        mock.patch.object(np, "searchsorted", strict_searchsorted),
        mock.patch.object(np, "flatnonzero", strict_flatnonzero),
        mock.patch.object(np, "nonzero", strict_nonzero),
        mock.patch.object(np, "add", _StrictUfunc(np.add, "add")),
        mock.patch.object(np, "minimum", _StrictUfunc(np.minimum, "minimum")),
        mock.patch.object(np, "maximum", _StrictUfunc(np.maximum, "maximum")),
    ):
        _accel.reset()
        try:
            yield
        finally:
            _accel.reset()


def test_geom_and_lights_reduceat_32bit_clean():
    img = np.arange(32 * 32 * 4, dtype=np.uint8).reshape(32, 32, 4)
    tris = np.array(
        [
            [[1.0, 1.0], [10.0, 1.0], [1.0, 10.0]],
            [[12.0, 12.0], [20.0, 12.0], [12.0, 20.0]],
            [[25.0, 25.0], [25.1, 25.0], [25.0, 25.1]],
        ]
        * 4,
        dtype=np.float64,
    )
    with _strict_wasm32_numpy():
        rows, cols, off = _geom.triangles_cells(img.shape, tris)
        assert off.dtype == np.int32 and len(rows) == len(cols) == int(off[-1])
        every, at = _geom.triangles_texels(img, tris)
        assert at.dtype == np.int32
        counts = np.diff(at)
        full = np.nonzero(counts)[0]
        sums = np.add.reduceat(every, at[:-1][full], axis=0)
        assert sums.shape == (len(full), 4)
        ix, iy, bary, at2 = _geom.texels_many(tris)
        assert at2.dtype == np.int32 and len(ix) == len(iy) == len(bary) == int(at2[-1])
        owner = np.repeat(np.arange(len(tris)), np.diff(at2))
        assert len(owner) == len(ix)


def test_damage_grid_uv_exposed_32bit_clean():
    rng = np.random.default_rng(621)
    pts = rng.uniform(-1.0, 1.0, size=(2200, 3)).tolist()
    queries = rng.uniform(-1.0, 1.0, size=(48, 3)).tolist()
    grid = dmg_core.Grid(pts, list(range(len(pts))), cell=0.15)
    # Also build a small grid to test _nearest_direct and a Uv1Field with mixed lens
    small_tris = [
        (
            ((x, y, 0.0), (x + 0.1, y, 0.0), (x, y + 0.1, 0.0)),
            [(0.1, 0.1), (0.2, 0.1), (0.1, 0.2)],
            (0, 0),
            b"\x01" * 8,
            True,
            (0.0, 0.0, 1.0),
        )
        for x in np.linspace(-0.5, 0.5, 6)
        for y in np.linspace(-0.5, 0.5, 6)
    ]
    field = dmg_uv.Uv1Field(small_tris, dmg_core.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)))
    items = [((0.05 * i, 0.02 * i, 0.0), (0, 0), b"\x01" * 8, True, False, (0.0, 0.0, 1.0), None) for i in range(40)]

    with _strict_wasm32_numpy():
        # _ranges + large Grid (> 2048 points exercises _ring_candidates + _score_nearest_chunk)
        r = dmg_core._ranges(np.array([0, 10, 20]), np.array([2, 3, 1]))
        assert r.tolist() == [0, 1, 10, 11, 12, 20]
        d_arr, i_arr, lens = grid.nearest_arrays(queries, k=6)
        assert lens.dtype == np.int32 and i_arr.dtype == np.int32 and len(d_arr) == int(lens.sum())
        # Uv1Field.lookup_many uniform path
        res = field.lookup_many(items)
        assert len(res) == len(items) and all(x is not None for x in res)
        # Uv1Field.lookup_many non-uniform lens path (exercises np.repeat + np.minimum.reduceat)
        orig_nearest_arrays = dmg_core.Grid.nearest_arrays

        def varied_lens(self, ps, k=16):
            d, idx, ln = orig_nearest_arrays(self, ps, k)
            # Trim the last item by 1 candidate so lens is non-uniform
            keep = np.ones(len(idx), dtype=bool)
            keep[-1] = False
            ln2 = ln.copy()
            ln2[-1] -= 1
            return d[keep], idx[keep], ln2

        with mock.patch.object(dmg_core.Grid, "nearest_arrays", varied_lens):
            res2 = field.lookup_many(items)
            assert len(res2) == len(items) and all(x is not None for x in res2)
        # exposed.zone_votes
        tri_pts = [((0.0, 0.0, 0.0), (0.3, 0.0, 0.0), (0.0, 0.3, 0.0))] * 5
        votes = dmg_exposed.zone_votes({}, 0, tri_pts)
        assert votes == [None] * 5


def test_rasterizers_32bit_clean():
    # dash_scene, dsf_materials, glass, plates, car_render
    with _strict_wasm32_numpy():
        # dash_scene._raster_mesh_fragments & _rasterize_curves_batch
        tri_arr = np.array([[0, 1, 2]], dtype=np.int32)
        px = np.array([1.0, 12.0, 1.0], dtype=np.float64)
        py = np.array([1.0, 1.0, 12.0], dtype=np.float64)
        uv = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]], dtype=np.float64)
        frags = dash_scene._raster_mesh_fragments(tri_arr, px, py, uv, (0, 0, 16, 16), need_uv=True)
        assert frags is not None and len(frags[0]) > 0
        cov = np.zeros((16, 16), dtype=np.float64)
        pts_c = np.array([[[1.0, 1.0], [12.0, 1.0], [1.0, 12.0]]], dtype=np.float64)
        uv_c = np.array([[[0.0, 0.0], [0.5, 0.0], [1.0, 1.0]]], dtype=np.float64)
        dash_scene._rasterize_curves_batch(cov, pts_c, uv_c, sign=1)
        assert cov.sum() > 0

        # dsf_materials._zbuffer_fragments & _zbuffer
        pos = np.array([[[0.0, 0.0, 1.0], [0.05, 0.0, 1.0], [0.0, 0.05, 1.0]]], dtype=np.float64)
        uvs = np.array([[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]], dtype=np.float64)
        s_idx, z_val, _, _ = dsf_materials._zbuffer_fragments(pos, uvs, 0.0, 0.0, 32, 32)
        assert len(s_idx) > 0 and len(z_val) == len(s_idx)
        depth, _ = dsf_materials._zbuffer(pos, uvs, 0.0, 0.0, 32, 32)
        assert np.isfinite(depth).any()

        # glass._bin_pane_csr
        g_tris = [(((0.0, 0.0), (0.2, 0.0), (0.0, 0.2)), None)]
        _span, _gw, _gh, touch, cells = glass._bin_pane_csr(g_tris, 0.0, 0.0)
        assert len(touch[3]) > 0 and len(cells[3]) >= 0

        # plates._depth_map_py
        v = np.array([[[0.0, 0.1, 0.5], [0.1, 0.1, 0.5], [0.0, 0.0, 0.5]]], dtype=np.float64)
        w, h = 40, 40
        p_depth = np.full(w * h, np.inf, dtype=np.float64)
        p_cls = np.zeros(w * h, dtype=np.int32)
        p_feat = np.zeros(w * h, dtype=np.int32)
        p_sec = np.full(w * h, -1, dtype=np.int32)
        plates._depth_map_py(
            ["bumper"],
            v,
            np.array([1], dtype=np.int32),
            np.array([0], dtype=np.int32),
            0.0,
            0.1,
            w,
            h,
            p_depth,
            p_cls,
            p_feat,
            p_sec,
            [],
            {},
        )
        assert np.isfinite(p_depth).any()

        # car_render._iter_fragments & _peel_modl_ordered
        sx = np.array([[1.0, 20.0, 1.0]], dtype=np.float64)
        sy = np.array([[1.0, 1.0, 20.0]], dtype=np.float64)
        sw = np.array([[0.5, 0.5, 0.5]], dtype=np.float64)
        chunks = list(car_render._iter_fragments(sx, sy, sw, 32, 32))
        assert chunks and sum(len(c[0]) for c in chunks) > 0
        seq = car_render._peel_modl_ordered(
            np.array([0, 0, 0], dtype=np.int32),
            np.array([5, 5, 7], dtype=np.int32),
            np.array([0.4, 0.6, 0.5], dtype=np.float64),
            np.array([1, 2, 3], dtype=np.int32),
            size=16,
            layers=2,
        )
        assert len(seq) == 2
