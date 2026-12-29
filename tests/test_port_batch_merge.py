"""MultiStream resource use and byte stability across a large merge (#1310)."""

import hashlib
import mmap
import struct
import tempfile
import weakref
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_dsfcar import leaf, node
from tests.test_host_free_integration import _make_minimal_archive

from dsfforza.build import car_manager, port_batch
from dsfforza.formats.chnk import write_chunk
from dsfforza.formats.vehicles import VSCT_RECORD


def _roster(work: Path) -> tuple[Path, list[dict]]:
    # Multiples of three keep the synthetic IDs disjoint from their +1000/+2000 variants.
    host = 3
    vanilla, _ = _make_minimal_archive(host, VSCT_RECORD.pack(host, 1, 2, 3, b"host", *range(6)) * 3)
    dsf = work / "vanilla.sp"
    dsf.write_bytes(vanilla.getvalue())
    results = []
    for i in range(1, 1201):
        sid = host + 3 * i
        car = {"spool_id": sid, "media": f"car{sid}"}
        entries = [node("VEHC", [leaf("TEST", struct.pack("<II", sid, kind))], align=11) for kind in range(3)]
        with (work / f"car{sid}.chnk").open("wb") as stream:
            write_chunk(stream, None, entries)
        results.append({**car, "host": host, "entry": car})
    return dsf, results


def test_large_merge_bounds_open_files_and_maps():
    # A Unix mmap normally duplicates the descriptor, even if the file object is closed.
    live = weakref.WeakSet()
    peak = 0

    def track(factory):
        def wrapped(*args, **kwargs):
            nonlocal peak
            resource = factory(*args, **kwargs)
            live.add(resource)
            peak = max(peak, sum(not item.closed for item in live))
            return resource

        return wrapped

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        dsf, results = _roster(work)
        out = work / "merged.sp"
        for map_file in (track(mmap.mmap), Mock(side_effect=OSError)):
            peak = 0
            with (
                patch.object(car_manager, "archive_uids", return_value=frozenset()),
                patch.object(car_manager, "archive_sound_ids", return_value=frozenset()),
                patch.object(Path, "open", track(Path.open)),
                patch.object(mmap, "mmap", map_file),
            ):
                cars, failed = port_batch.merge(dsf, out, results, work, root_limit=5000)
            assert not failed and len(cars) == 1200
            assert all(item.closed for item in live)
            assert 0 < peak < 16
            # Entire merged archive from the original eager MultiStream at 90734d9d.
            expected = "7391020fd05e6542b948c0d1e654c89a60524db981a41e3fe3308a7e3be70f39"
            assert hashlib.sha256(out.read_bytes()).hexdigest() == expected
