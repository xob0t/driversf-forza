"""DDS, XDS, carbin, compression, GR2 and audio codecs."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_I16_P, _C_I32_P, _C_I64, _C_I64_P, _C_U8_P


def dds_colour_blocks(px: np.ndarray) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    px_c = np.ascontiguousarray(px, dtype=np.uint8)
    if px_c.size % 48 != 0:
        return None
    px_c = px_c.reshape(-1, 16, 3)
    out = np.empty((len(px_c), 8), dtype=np.uint8)
    lib.dsff_dds_colour_blocks(px_c.ctypes.data_as(_C_U8_P), len(px_c), out.ctypes.data_as(_C_U8_P))
    return out


def dds_alpha_blocks(alpha: np.ndarray) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    a_c = np.ascontiguousarray(alpha, dtype=np.uint8)
    if a_c.size % 16 != 0:
        return None
    a_c = a_c.reshape(-1, 16)
    out = np.empty((len(a_c), 8), dtype=np.uint8)
    lib.dsff_dds_alpha_blocks(a_c.ctypes.data_as(_C_U8_P), len(a_c), out.ctypes.data_as(_C_U8_P))
    return out


def _valid_dxt_dims(rgba: bytes | bytearray, width: int, height: int) -> tuple[int, int] | None:
    w, h = int(width), int(height)
    if w <= 0 or h <= 0 or w % 4 != 0 or h % 4 != 0 or w > 0x7FFFFFFF or h > 0x7FFFFFFF:
        return None
    if len(rgba) != w * h * 4:
        return None
    return w, h


def dds_encode_dxt1(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    dims = _valid_dxt_dims(rgba, width, height)
    if dims is None:
        return None
    w, h = dims
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = np.empty(((w // 4) * (h // 4), 8), dtype=np.uint8)
    lib.dsff_dds_encode_dxt1(src.ctypes.data_as(_C_U8_P), w, h, out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def dds_encode_dxt5(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    dims = _valid_dxt_dims(rgba, width, height)
    if dims is None:
        return None
    w, h = dims
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = np.empty(((w // 4) * (h // 4), 16), dtype=np.uint8)
    lib.dsff_dds_encode_dxt5(src.ctypes.data_as(_C_U8_P), w, h, out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def sound_sweep_loop(
    bank_rpm: np.ndarray,
    grid: np.ndarray,
    xf_grid: np.ndarray | None,
    vol_grid: np.ndarray,
    step_grid: np.ndarray,
    src: np.ndarray,
    out: np.ndarray,
) -> bool:
    lib = runtime._load_kernel()
    if lib is None or not out.flags.c_contiguous or not out.flags.writeable or out.dtype != np.float64:
        return False
    rpm_c = np.ascontiguousarray(bank_rpm, dtype=np.float64).ravel()
    grid_c = np.ascontiguousarray(grid, dtype=np.float64).ravel()
    vol_c = np.ascontiguousarray(vol_grid, dtype=np.float64).ravel()
    step_c = np.ascontiguousarray(step_grid, dtype=np.float64).ravel()
    src_c = np.ascontiguousarray(src, dtype=np.float64).ravel()
    if (
        len(out) != len(rpm_c)
        or len(src_c) == 0
        or len(grid_c) < 2
        or len(vol_c) != len(grid_c)
        or len(step_c) != len(grid_c)
    ):
        return False
    if xf_grid is not None:
        xf_c = np.ascontiguousarray(xf_grid, dtype=np.float64).ravel()
        if len(xf_c) != len(grid_c):
            return False
        xf_p = xf_c.ctypes.data_as(_C_DBL_P)
    else:
        xf_p = ctypes.cast(0, _C_DBL_P)
    rc = lib.dsff_sound_sweep_loop(
        rpm_c.ctypes.data_as(_C_DBL_P),
        len(rpm_c),
        grid_c.ctypes.data_as(_C_DBL_P),
        len(grid_c),
        xf_p,
        vol_c.ctypes.data_as(_C_DBL_P),
        step_c.ctypes.data_as(_C_DBL_P),
        src_c.ctypes.data_as(_C_DBL_P),
        len(src_c),
        out.ctypes.data_as(_C_DBL_P),
    )
    return rc == 0


def ima_encode_blocks(x: np.ndarray, start: np.ndarray):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    x_c = np.ascontiguousarray(x, dtype=np.int32).reshape(-1, 64)
    s_c = np.ascontiguousarray(start, dtype=np.int32).ravel()
    n = len(x_c)
    nibs = np.empty((n, 64), dtype=np.int32)
    end_idx = np.empty(n, dtype=np.int64)
    err = np.empty(n, dtype=np.float64)
    lib.dsff_ima_encode_blocks(
        x_c.ctypes.data_as(_C_I32_P),
        s_c.ctypes.data_as(_C_I32_P),
        n,
        nibs.ctypes.data_as(_C_I32_P),
        end_idx.ctypes.data_as(_C_I64_P),
        err.ctypes.data_as(_C_DBL_P),
    )
    return nibs, end_idx, err


def ima_decode_blocks(raw: np.ndarray) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    raw_c = np.ascontiguousarray(raw, dtype=np.uint8).reshape(-1, 36)
    n = len(raw_c)
    out = np.empty((n, 64), dtype=np.int64)
    lib.dsff_ima_decode_blocks(raw_c.ctypes.data_as(_C_U8_P), n, out.ctypes.data_as(_C_I64_P))
    return out


def dds_decode_rgba(blocks: bytes, width: int, height: int, *, is_dxt5: bool) -> bytearray | None:
    lib = runtime._load_kernel()
    if lib is None or width <= 0 or height <= 0:
        return None
    bw, bh = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    need = bw * bh * (16 if is_dxt5 else 8)
    if len(blocks) < need:
        return None
    blk_c = np.frombuffer(blocks, dtype=np.uint8, count=need)
    if not blk_c.flags.c_contiguous:
        blk_c = np.ascontiguousarray(blk_c)
    out = bytearray(width * height * 4)
    dst = np.frombuffer(out, dtype=np.uint8)
    lib.dsff_dds_decode_rgba(
        blk_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        1 if is_dxt5 else 0,
        dst.ctypes.data_as(_C_U8_P),
    )
    return out


def lzx_decompress(
    data: bytes | bytearray | memoryview,
    size: int,
    window_bits: int = 17,
) -> tuple[int, bytes | int] | None:
    lib = runtime._load_kernel()
    if lib is None or size < 0:
        return None
    src_arr = np.frombuffer(data, dtype=np.uint8)
    src_len = int(src_arr.size)
    if src_len > 0 and not src_arr.flags.c_contiguous:
        src_arr = np.ascontiguousarray(src_arr)
    src_ptr = src_arr.ctypes.data_as(_C_U8_P) if src_len > 0 else _C_U8_P()
    out = bytearray(size)
    dst_arr = np.frombuffer(out, dtype=np.uint8)
    dst_ptr = dst_arr.ctypes.data_as(_C_U8_P) if size > 0 else _C_U8_P()
    written = _C_I64(0)
    rc = int(
        lib.dsff_lzx_decompress(
            src_ptr,
            src_len,
            dst_ptr,
            int(size),
            int(window_bits),
            ctypes.byref(written),
        )
    )
    if rc == 0:
        return 0, bytes(out)
    return rc, int(written.value)


def dds_downsample_rgba(rgba: bytes | bytearray, width: int, height: int) -> tuple[bytearray, int, int] | None:
    """2x2 RGBA8 box filter matching `formats/dds.py:downsample` bit-for-bit (requires width, height >= 2)."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    w, h = int(width), int(height)
    if w < 2 or h < 2 or w > 0x7FFFFFFF or h > 0x7FFFFFFF or len(rgba) < w * h * 4:
        return None
    w2, h2 = w // 2, h // 2
    src = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4)
    out = bytearray(w2 * h2 * 4)
    dst = np.frombuffer(out, dtype=np.uint8)
    rc = lib.dsff_dds_downsample_rgba(src.ctypes.data_as(_C_U8_P), w, h, dst.ctypes.data_as(_C_U8_P))
    return (out, w2, h2) if rc == 0 else None


def ima_lookahead_blocks(x: np.ndarray, blocks: np.ndarray, lengths) -> bool:
    """In-place IMA ADPCM lookahead block refinement matching `wwise_bank._lookahead_blocks` bit-for-bit."""
    lib = runtime._load_kernel()
    if lib is None:
        return False
    x_c = np.ascontiguousarray(x, dtype=np.int32)
    if x_c.ndim != 2 or x_c.shape[1] != 64:
        return False
    n_blocks = len(x_c)
    if (
        not blocks.flags.c_contiguous
        or not blocks.flags.writeable
        or blocks.dtype != np.uint8
        or blocks.shape != (n_blocks, 36)
    ):
        return False
    len_c = np.ascontiguousarray(lengths, dtype=np.int64).ravel()
    x_p = x_c.ctypes.data_as(_C_I32_P) if n_blocks else ctypes.cast(0, _C_I32_P)
    b_p = blocks.ctypes.data_as(_C_U8_P) if n_blocks else ctypes.cast(0, _C_U8_P)
    l_p = len_c.ctypes.data_as(_C_I64_P) if len(len_c) else ctypes.cast(0, _C_I64_P)
    rc = lib.dsff_ima_lookahead_blocks(x_p, b_p, n_blocks, l_p, len(len_c))
    return rc == 0


def xds_untile(payload: bytes | bytearray | memoryview, blocks_w: int, blocks_h: int, block_size: int) -> bytes | None:
    """Xbox 360 tiled texture untiler + 16-bit byte swap matching `formats/xds.py:untile` bit-for-bit."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    bw, bh, bs = int(blocks_w), int(blocks_h), int(block_size)
    if bw <= 0 or bh <= 0 or bs < 2 or bs > 64 or (bs & (bs - 1)) != 0 or bw > 0x7FFFFFFF or bh > 0x7FFFFFFF:
        return None
    src = np.frombuffer(payload, dtype=np.uint8)
    out = np.empty(bw * bh * bs, dtype=np.uint8)
    src_p = src.ctypes.data_as(_C_U8_P) if len(src) else ctypes.cast(0, _C_U8_P)
    rc = lib.dsff_xds_untile(src_p, len(src), bw, bh, bs, out.ctypes.data_as(_C_U8_P))
    return out.tobytes() if rc == 0 else None


def gr2_deltas(
    parents: np.ndarray,
    is_const: np.ndarray,
    const_mats: np.ndarray,
    knot_offs: np.ndarray,
    ctrl_offs: np.ndarray,
    knots: np.ndarray,
    controls: np.ndarray,
    basis: np.ndarray,
    basis_inv: np.ndarray,
    mesh_bone_idx: np.ndarray,
    inverse_world: np.ndarray,
    time: float,
) -> np.ndarray | None:
    """Exact C++ GR2 skeleton evaluation matching `formats/forza_gr2.py:Model.deltas`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    n_bones = int(parents.shape[0])
    n_mesh = int(mesh_bone_idx.shape[0])
    out = np.empty((n_mesh, 4, 4), dtype=np.float64)
    if n_mesh == 0:
        return out
    rc = lib.dsff_gr2_deltas(
        n_bones,
        parents.ctypes.data_as(_C_I32_P),
        is_const.ctypes.data_as(_C_U8_P),
        const_mats.ctypes.data_as(_C_DBL_P),
        knot_offs.ctypes.data_as(_C_I32_P),
        ctrl_offs.ctypes.data_as(_C_I32_P),
        knots.ctypes.data_as(_C_DBL_P) if knots.size else ctypes.cast(0, _C_DBL_P),
        controls.ctypes.data_as(_C_DBL_P) if controls.size else ctypes.cast(0, _C_DBL_P),
        basis.ctypes.data_as(_C_DBL_P),
        basis_inv.ctypes.data_as(_C_DBL_P),
        n_mesh,
        mesh_bone_idx.ctypes.data_as(_C_I32_P),
        inverse_world.ctypes.data_as(_C_DBL_P),
        float(time),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def carbin_decode_pool(
    raw: bytes | memoryview,
    count: int,
    size: int,
    target_min: tuple[float, float, float],
    target_max: tuple[float, float, float],
    offset: tuple[float, float, float],
) -> (
    tuple[
        np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, tuple[float, float, float]
    ]
    | None
):
    """Exact single-pass C++ decoder matching `formats/carbin.py:_decode_pool`."""
    lib = runtime._load_kernel()
    if lib is None or count < 0 or size not in (28, 32):
        return None
    raw_arr = np.frombuffer(raw, dtype=np.uint8, count=count * size)
    extra_len = size - 24
    pos = np.empty((count, 3), dtype=np.float64)
    nrm = np.empty((count, 3), dtype=np.float64)
    uv0 = np.empty((count, 2), dtype=np.float64)
    uv1 = np.empty((count, 2), dtype=np.float64)
    ao = np.empty(count, dtype=np.uint8)
    extra = np.empty((count, extra_len), dtype=np.uint8)
    quat = np.empty((count, 4), dtype=np.int16)
    pos_step = np.empty(3, dtype=np.float64)
    if count == 0:
        pos_step[:] = 0.0
        return pos, nrm, uv0, uv1, ao, extra, quat, (0.0, 0.0, 0.0)
    tmin = np.asarray(target_min, dtype=np.float64)
    tmax = np.asarray(target_max, dtype=np.float64)
    off = np.asarray(offset, dtype=np.float64)
    rc = lib.dsff_carbin_decode_pool(
        raw_arr.ctypes.data_as(_C_U8_P),
        count,
        size,
        tmin.ctypes.data_as(_C_DBL_P),
        tmax.ctypes.data_as(_C_DBL_P),
        off.ctypes.data_as(_C_DBL_P),
        pos.ctypes.data_as(_C_DBL_P),
        nrm.ctypes.data_as(_C_DBL_P),
        uv0.ctypes.data_as(_C_DBL_P),
        uv1.ctypes.data_as(_C_DBL_P),
        ao.ctypes.data_as(_C_U8_P),
        extra.ctypes.data_as(_C_U8_P),
        quat.ctypes.data_as(_C_I16_P),
        pos_step.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return pos, nrm, uv0, uv1, ao, extra, quat, (float(pos_step[0]), float(pos_step[1]), float(pos_step[2]))


def carbin_decode_indices(
    raw: bytes | memoryview,
    count: int,
    elem_size: int,
    index_type: int,
) -> np.ndarray | None:
    """Exact C++ raw big-endian index buffer -> (T, 3) int32 triangles."""
    lib = runtime._load_kernel()
    if lib is None or count < 0 or elem_size not in (2, 4) or index_type not in (4, 6):
        return None
    if count < 3:
        return np.empty((0, 3), dtype=np.int32)
    max_tris = (count // 3) if index_type == 4 else (count - 2)
    raw_arr = np.frombuffer(raw, dtype=np.uint8, count=count * elem_size)
    out = np.empty((max_tris, 3), dtype=np.int32)
    n_tris = int(
        lib.dsff_carbin_decode_indices(
            raw_arr.ctypes.data_as(_C_U8_P),
            count,
            elem_size,
            index_type,
            out.ctypes.data_as(_C_I32_P),
        )
    )
    if n_tris < 0:
        return None
    return out if n_tris == max_tris else out[:n_tris]


def oodle1_decompress(data: bytes | memoryview, stop16: int, stop8: int, size: int) -> bytes | None:
    """Exact C++ Oodle1 decompression matching `formats/oodle1.py:decompress`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    if len(data) <= 36 or not (0 <= stop16 <= stop8 <= size):
        raise ValueError("invalid Oodle1 header")
    src = np.frombuffer(data, dtype=np.uint8)
    out = np.empty(size, dtype=np.uint8)
    rc = int(
        lib.dsff_oodle1_decompress(
            src.ctypes.data_as(_C_U8_P),
            int(src.size),
            int(stop16),
            int(stop8),
            int(size),
            out.ctypes.data_as(_C_U8_P) if size > 0 else ctypes.cast(0, _C_U8_P),
        )
    )
    if rc == 0:
        return out.tobytes()
    if rc == -3:
        raise ValueError("truncated Oodle1 stream")
    if rc == -2:
        raise ValueError("invalid Oodle1 stream")
    return None


def gr2_bind_rig(
    parents: np.ndarray,
    is_const: np.ndarray,
    const_mats: np.ndarray,
    knot_offs: np.ndarray,
    ctrl_offs: np.ndarray,
    knots: np.ndarray,
    controls: np.ndarray,
    basis: np.ndarray,
    basis_inv: np.ndarray,
    mesh_bone_idx: np.ndarray,
    inverse_world: np.ndarray,
) -> tuple | None:
    """Pre-bind ctypes pointers for repeated `dsff_gr2_deltas` calls on a packed rig."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    return (
        lib,
        lib.dsff_gr2_deltas,
        int(parents.shape[0]),
        int(mesh_bone_idx.shape[0]),
        parents.ctypes.data_as(_C_I32_P),
        is_const.ctypes.data_as(_C_U8_P),
        const_mats.ctypes.data_as(_C_DBL_P),
        knot_offs.ctypes.data_as(_C_I32_P),
        ctrl_offs.ctypes.data_as(_C_I32_P),
        knots.ctypes.data_as(_C_DBL_P) if knots.size else ctypes.cast(0, _C_DBL_P),
        controls.ctypes.data_as(_C_DBL_P) if controls.size else ctypes.cast(0, _C_DBL_P),
        basis.ctypes.data_as(_C_DBL_P),
        basis_inv.ctypes.data_as(_C_DBL_P),
        mesh_bone_idx.ctypes.data_as(_C_I32_P),
        inverse_world.ctypes.data_as(_C_DBL_P),
        (
            parents,
            is_const,
            const_mats,
            knot_offs,
            ctrl_offs,
            knots,
            controls,
            basis,
            basis_inv,
            mesh_bone_idx,
            inverse_world,
        ),
    )


def gr2_deltas_bound(bound: tuple, time: float) -> np.ndarray | None:
    """Fast `dsff_gr2_deltas` call using pre-bound rig pointers (1 ctypes cast per call)."""
    lib = runtime._load_kernel()
    if lib is None or lib is not bound[0]:
        return None
    n_mesh = bound[3]
    out = np.empty((n_mesh, 4, 4), dtype=np.float64)
    if n_mesh == 0:
        return out
    rc = bound[1](
        bound[2],
        bound[4],
        bound[5],
        bound[6],
        bound[7],
        bound[8],
        bound[9],
        bound[10],
        bound[11],
        bound[12],
        n_mesh,
        bound[13],
        bound[14],
        float(time),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def dds_encode_mips(
    rgba,
    width: int,
    height: int,
    mips: int,
    *,
    is_dxt5: bool = True,
    skip_mip0_alpha: bool = False,
) -> tuple[int, bytes] | None:
    """Fused C++17+SSE2 mip-chain DXT1/DXT5 encoder matching `formats/dds.py:dds_file`."""
    lib = runtime._load_kernel()
    if lib is None or width < 4 or height < 4 or (width & 3) or (height & 3) or mips < 1:
        return None
    bpb = 16 if is_dxt5 else 8
    w, h = int(width), int(height)
    total = 0
    actual = 0
    for n in range(mips):
        if (w & 3) or (h & 3):
            return None
        total += (w // 4) * (h // 4) * bpb
        actual = n + 1
        if n + 1 < mips:
            w, h = w // 2, h // 2
            if w < 4 or h < 4:
                break
    if isinstance(rgba, np.ndarray):
        src = (
            rgba if (rgba.dtype == np.uint8 and rgba.flags.c_contiguous) else np.ascontiguousarray(rgba, dtype=np.uint8)
        )
        if src.nbytes < width * height * 4:
            return None
    else:
        src = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4)
    out = np.empty(total, dtype=np.uint8)
    rc = lib.dsff_dds_encode_mips(
        src.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        actual,
        1 if is_dxt5 else 0,
        1 if skip_mip0_alpha else 0,
        out.ctypes.data_as(_C_U8_P),
    )
    if rc != actual:
        return None
    return actual, out.tobytes()


def ima_encode_many(x: np.ndarray, lengths: list[int] | np.ndarray, *, lookahead: bool = False) -> np.ndarray | None:
    """Exact fused C++17+SSE2 replacement for `wwise_bank.encode_ima_many`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    x_c = np.ascontiguousarray(x, dtype=np.int32)
    if x_c.ndim != 2 or x_c.shape[1] != 64:
        return None
    len_c = np.ascontiguousarray(lengths, dtype=np.int64)
    if len_c.ndim != 1:
        return None
    n_blocks = int(x_c.shape[0])
    out = np.empty((n_blocks, 36), dtype=np.uint8)
    rc = lib.dsff_ima_encode_many(
        x_c.ctypes.data_as(_C_I32_P) if n_blocks else ctypes.cast(0, _C_I32_P),
        n_blocks,
        len_c.ctypes.data_as(_C_I64_P) if len_c.size else ctypes.cast(0, _C_I64_P),
        int(len_c.size),
        1 if lookahead else 0,
        out.ctypes.data_as(_C_U8_P) if n_blocks else ctypes.cast(0, _C_U8_P),
    )
    if rc != 0:
        return None
    return out
