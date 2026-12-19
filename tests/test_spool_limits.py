"""Kind-2 retries, using synthetic CHNK records and the production size checks."""

import copy
import io
import struct
from functools import partial
from unittest.mock import patch

from dsfforza.build import port_car, spool_limits
from dsfforza.formats import chnk
from dsfforza.formats.chnk import child


def _entry(tag, data, name=b"", align=4):
    e = chnk.Entry(tag, 0, 0, 4, align, name.decode() or None, name_raw=name)
    if isinstance(data, list):
        e.children = data
    else:
        e.payload = data
    return e


def _exterior():
    params = [
        _entry("MARP", struct.pack("<32s4fI", b"g_vec4FinalTintColour", i, 1, 2, 3, 3), b"Render Method Parameter")
        for i in range(16)
    ]
    method = _entry("MARC", [_entry("MARH", bytes(40)), *params], b"Render Method Container")
    maco = _entry("MACO", [method], b"custom name")
    drsp = _entry("DRSP", [maco])
    return _entry("VEHC", [_entry("MDXN", [drsp]), _entry("NONR", bytes(32))], b"example", 12)


def _check(vehc, limit, nonr=0x1000):
    return port_car.check_entry(vehc, 2, {2: nonr}, {2: limit})[1]


def _recover(vehc, candidate, limit, nonr=0x1000):
    return spool_limits.recover_cabin(
        None,
        None,
        bytes(4),
        vehc,
        [(copy.deepcopy(candidate), {"cabin": "whole"})],
        partial(_check, limit=limit, nonr=nonr),
    )


def _fallback():
    fallback = _exterior()
    child(child(fallback, "MDXN"), "DRSP").children.clear()
    return fallback


def test_recheck_all_limits_and_preserve_failed_fallback():
    vehc = _fallback()
    original = copy.deepcopy(vehc)
    candidate = _exterior()
    drsp = child(child(candidate, "MDXN"), "DRSP")
    with patch.object(spool_limits.chassis_variants, "fill"):
        assert not _recover(vehc, candidate, 1)
        assert not _recover(vehc, candidate, 0x2C0000, 31)
        assert not _recover(vehc, candidate, chnk.entry_size(child(vehc, "MDXN")))
        drsp.children.extend(_entry("SBMC", [_entry("SBBH", bytes(72))]) for _ in range(chnk.ENTRY_LIMIT))
        assert not _recover(vehc, candidate, 0x2C0000)
        drsp.children = [drsp.children[0], _entry("MATX", bytes(0x280000))]
        assert not _recover(vehc, candidate, 0x2C0000)
    assert vehc == original


def test_variant_growth_must_fit_without_filling_real_entry():
    candidate = _exterior()
    full = chnk.entry_size(child(candidate, "MDXN"))
    vehc = _fallback()
    original = copy.deepcopy(vehc)

    def add_variant(_stream, _full, _interior, trial, _seed, **_kwargs):
        # The original fallback fits, but extra variant records push the packed candidate over.
        child(child(trial, "MDXN"), "DRSP").children.append(_entry("MDID", bytes(full // 2)))

    with patch.object(spool_limits.chassis_variants, "fill", add_variant):
        assert not _recover(vehc, candidate, full - 1)
        assert vehc == original
        assert _recover(vehc, candidate, full * 2) == {"cabin": "whole"}
        assert [e.tag for e in child(child(vehc, "MDXN"), "DRSP").children] == ["MACO"]


def test_round_trip_keeps_custom_names_and_parameter_payloads():
    candidate = _exterior()
    full = chnk.entry_size(child(candidate, "MDXN"))
    vehc = _fallback()
    with patch.object(spool_limits.chassis_variants, "fill"):
        assert _recover(vehc, candidate, full - 1) == {"cabin": "whole"}
    assert not _check(vehc, full - 1)
    out = io.BytesIO()
    chnk.write_chunk(out, None, [vehc])
    saved = chnk.read_chunk(out).entries[0]
    maco = child(child(child(saved, "MDXN"), "DRSP"), "MACO")
    assert maco.name_raw == b"custom name"
    method = child(maco, "MARC")
    assert not method.name_raw
    params = [e for e in method.children if e.tag == "MARP"]
    assert len(params) == 16
    for i, entry in enumerate(params):
        assert entry.align_log2 == 2 and entry.offset % 4 == 0 and not entry.name_raw
        assert chnk.leaf_bytes(out, entry) == struct.pack("<32s4fI", b"g_vec4FinalTintColour", i, 1, 2, 3, 3)


def test_unknown_parameter_layout_and_labels_are_preserved():
    drsp = child(child(_exterior(), "MDXN"), "DRSP")
    method = child(child(drsp, "MACO"), "MARC")
    custom = _entry("MARP", bytes(64), b"named parameter")
    other = _entry("DATA", bytes(52), b"Render Method Parameter")
    outside = _entry("MARP", bytes(52), b"Render Method Parameter")
    method.children.extend([custom, other])
    drsp.children.append(outside)
    before = copy.deepcopy([custom, other, outside])
    spool_limits.compact_materials(drsp)
    assert [custom, other, outside] == before


def _draws():
    def sub(uid, base, first):
        data = struct.pack("<8s8s8s8sI12x8sII8x", uid, b"material", b"vertices", bytes(8), base, b"indexbuf", first, 3)
        return _entry("SBMC", [_entry("SBBH", data)])

    # Same position, different skin/damage bytes. One exact duplicate and
    # one unreferenced vertex. The first two passes share a range.
    a, b, c = bytes(32), bytes(20) + b"skin" + bytes(8), bytes(24) + b"damage!!"
    vb = _entry(
        "VXCK", [_entry("VXHD", struct.pack("<8sII", b"vertices", 7, 32)), _entry("VXDT", a + b + a + c + a + b + c)]
    )
    ib = _entry(
        "IXCK",
        [_entry("IXHD", struct.pack("<8sII", b"indexbuf", 6, 2)), _entry("IXDT", struct.pack("<6H", 2, 1, 0, 0, 2, 1))],
    )
    return _entry("DRSP", [sub(b"first", 0, 0), sub(b"twin", 0, 0), sub(b"last", 4, 3), vb, ib])


def _expanded(drsp):
    data = child(child(drsp, "VXCK"), "VXDT").payload
    indices = child(child(drsp, "IXCK"), "IXDT").payload
    for sub in drsp.children[:3]:
        h = child(sub, "SBBH").payload
        base = struct.unpack_from("<I", h, 32)[0]
        first, n = struct.unpack_from("<II", h, 56)
        rows = [base + i for i in struct.unpack_from(f"<{n}H", indices, first * 2)]
        yield h[:32], h[36:], [data[i * 32 : (i + 1) * 32] for i in rows]


def test_vertices_keep_every_corner_and_shared_draw_range():
    drsp = _draws()
    before = list(_expanded(drsp))
    assert spool_limits.compact_vertices(drsp)
    assert list(_expanded(drsp)) == before
    vb = child(drsp, "VXCK")
    assert len(child(vb, "VXDT").payload) == 5 * 32
    assert struct.unpack("<8sII", child(vb, "VXHD").payload) == (b"vertices", 5, 32)


def test_decline_other_streams_conflicting_aliases_and_invalid_ranges():
    for offset in (24, 32, 36, 48, 56, 60, 64):
        drsp = _draws()
        h = child(drsp.children[1], "SBBH")
        h.payload = h.payload[:offset] + b"\xff" + h.payload[offset + 1 :]
        before = copy.deepcopy(drsp)
        assert not spool_limits.compact_vertices(drsp)
        assert drsp == before


def test_u16_boundary():
    drsp = _draws()
    drsp.children = drsp.children[2:]
    sub, vb, ib = drsp.children
    h = child(sub, "SBBH")
    h.payload = h.payload[:32] + bytes(16) + h.payload[48:56] + struct.pack("<II", 0, 65538) + bytes(8)
    child(vb, "VXHD").payload = struct.pack("<8sII", b"vertices", 65536, 4)
    child(vb, "VXDT").payload = struct.pack("<65536I", *range(65536))
    child(ib, "IXHD").payload = struct.pack("<8sII", b"indexbuf", 65538, 2)
    child(ib, "IXDT").payload = struct.pack("<65538H", *range(65536), 0, 65535)
    original = copy.deepcopy(drsp)
    assert spool_limits.compact_vertices(drsp)
    assert drsp == original
