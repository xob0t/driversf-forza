"""Build a disposable stock chassis-variant probe for research/pop-up-headlamps.md."""

import struct

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.formats import chnk, upvh


def swap_variants(data: bytes) -> bytes:
    """Exchange adjacent chassis choices and the same bits in their panel membership masks."""
    records = upvh.parse(data).records
    roles = sorted(r.role for r in records if r.type == 5)
    if roles not in ([0x100, 0x101], [0x100, 0x101, 0x102, 0x103]):
        raise ValueError("expected two or four stock chassis choices")
    result = bytearray(data)
    for record in records:
        offset = upvh.HEADER_SIZE + upvh.RECORD_SIZE * record.index
        if record.type == 5:
            # 0088CC9F and 0088CDB2 use the low byte as the chassis index.
            result[offset + 0x0A] ^= 1
        elif record.type in (1, 6, 2, 7):
            # 0088CD60..0088CD93 and 00871F36..00871F57 read the same bits.
            (mask,) = struct.unpack_from("<H", data, offset + 0x32)
            for i in range(0, len(roles), 2):
                if (mask >> i) & 3 in (1, 2):
                    mask ^= 3 << i
            struct.pack_into("<H", result, offset + 0x32, mask)
    return bytes(result)


def main() -> None:
    gentle.set_idle()
    destination = REPO / "out/popup/swapped.sp"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with jobpool.acquire("popup fixture"), (REPO / "out/vanilla/Install/dngvehicles.sp").open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        for spool_id in (210, 213, 217):
            car = upvh.entries_for(stream, root.entries, spool_id, None)[0]
            leaf = chnk.child(chnk.child(car, "NONR"), "UPVH")
            source = chnk.leaf_bytes(stream, leaf)
            leaf.payload = swap_variants(source)
            assert swap_variants(leaf.payload) == source
        with destination.open("wb") as out:
            chnk.write_chunk(out, stream, root.entries, root.version)
    print(destination)


if __name__ == "__main__":
    main()
