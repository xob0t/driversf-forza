# DSFZ compressed car packages (v1 & v2)

Updated: 2026-12-29

Wire format and reversible `F1` CHNK pre-filter specification for compressed `car.sp` packages
(`#1312`). `dsfcars.asi` advertises `archive.compressed_packages` (v1, raw DEFLATE) and
`archive.compressed_packages_v2` (v2, raw Zstd and Zstd + `F1` unfilter) while remaining fully
backward-compatible with plain `CHNK` v3/v4 and DSFZ v1 packages.

## 1. Container wire format (v1 & v2)

DSFZ v2 keeps the exact 32-byte header and 40-byte per-entry descriptor layout of DSFZ v1
(`tools/asi/src/mod_archive.cpp`, `DsfzHeader` / `DsfzEntry`), little-endian and packed:

### Header (32 bytes)

| Offset | Type | Field | Values |
| --- | --- | --- | --- |
| `0x00` | `4s` | `magic` | `"DSFZ"` (`0x5A465344`) |
| `0x04` | `u32` | `format_version` | `1` (DSFZ v1) or `2` (DSFZ v2) |
| `0x08` | `u32` | `codec` | `1` = raw DEFLATE (RFC 1951), `2` = raw Zstandard frame, `3` = Zstandard frame + `F1` CHNK pre-filter |
| `0x0C` | `u32` | `root_version` | `3` (peak sector-rounded VEHC read `<= 0x280000`) or `4` (`<= 0x2000000`) |
| `0x10` | `u32` | `entry_count` | `3` (VEHC kinds 0, 1, 2: full, interior, exterior) |
| `0x14` | `u32` | `flags` | `0` (reserved; non-zero rejected) |
| `0x18` | `u32` | `vsct_offset` | Byte offset of the 84-byte uncompressed `VSCT` payload |
| `0x1C` | `u32` | `vsct_size` | `84` (`3 * 28` bytes) |

- **Version/codec compatibility:** `dsfcars.asi` with `archive.compressed_packages_v2` accepts
  `format_version` `1` or `2` with `codec` in `{1, 2, 3}`, rejecting any other version or codec
  at `pkg_open_dsfz`. Legacy plugins (advertising only `archive.compressed_packages`) require
  `format_version == 1 && codec == 1`, so v2 packages are rejected cleanly both by capability
  check (`dsfcar.requires_of`) and at file-open time.

### Entry table (3 × 40 = 120 bytes, starting at `0x20`)

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| `0x00` | `16s` | `chnk` | Original Reflections 16-byte `Entry` (`<4sIBBBBI`: `tag="VEHC"`, `offset`, `version`, `name_len`, `align_log2`, `flag`, `size`) |
| `0x10` | `u32` | `nonr_size` | Size of the `NONR` child inside this `VEHC` (`0` if absent; validated `<= chnk.size`) |
| `0x14` | `u32` | `stored_offset` | Byte offset of compressed payload in the DSFZ file |
| `0x18` | `u32` | `stored_size` | Byte length of compressed payload (`>= 2`, within file bounds) |
| `0x1C` | `u32` | `unpacked_size` | Exact uncompressed span `entry_span(chnk)` (`align_up(size + ((name_len + 3) & ~3), 1 << align_log2)`) |
| `0x20` | `u32` | `name_offset` | Byte offset of uncompressed entry name (`0` when `name_len == 0`) |
| `0x24` | `u32` | `crc32` | IEEE 802.3 CRC-32 (`0xEDB88320`) of the **final uncompressed, unfiltered** `unpacked_size` bytes |

### Body

1. Uncompressed 84-byte `VSCT` records at `vsct_offset`.
2. Uncompressed entry names (if any) at each entry's `name_offset` (`h_name` reads them without
   decompressing).
3. Three independently compressed `VEHC` payloads (kinds 0, 1, 2), because `Driver.exe` streams
   each kind independently into the shared 32 MiB spool buffer.

### Codec contract

- **`codec = 1` (raw DEFLATE):** RFC 1951 raw stream (no zlib/gzip wrapper). Must consume all
  `stored_size` bytes and output exactly `unpacked_size` bytes.
- **`codec = 2` (raw Zstd):** Single-pass `ZSTD_decompressDCtx` frame supporting `window_log`
  up to `25` (32 MiB, matching `g_vehicle_buffer`; single-pass mode decompresses directly into
  the destination buffer with no separate window allocation). Must consume all `stored_size`
  bytes and output exactly `unpacked_size` bytes.
- **`codec = 3` (Zstd + `F1`):** Same Zstd decompression into the destination buffer, followed
  immediately by the in-place reversible `F1` unfilter over `[buf, buf + unpacked_size)`.
- **Integrity check (all codecs):** After decode (and `F1` unfilter for `codec = 3`), verify
  `crc32_ieee(buf, unpacked_size) == entry.crc32` and `u32_le(buf[0:4]) == "CHNK"`. On any
  failure, zero the entire caller buffer and return `0`.

## 2. Reversible in-place `F1` CHNK pre-filter (`codec = 3`)

Across real FH4, FM4, and FH1 `VEHC`s, `DXTC` + `VXDT` + `IXDT` represent 93%–96% of all
bytes (`#1312`). The `F1` filter transforms only those leaf payloads **in place** without
changing any byte length, offset, CHNK header, entry table, alignment filler (`'>'`), entry
name, DDS header, `VXHD`, or `IXHD`. Therefore:

- `len(filter_f1(raw)) == len(raw)`
- `unfilter_f1(filter_f1(raw)) == raw` (bit-for-bit identical)
- Zero sideband metadata is stored in DSFZ; all parameters come from the intact DDS/VXHD/IXHD
  headers already inside the CHNK tree.

### 2.1 CHNK tree walk (exact rules for both encoder and decoder)

Start at `base = 0`, `span = unpacked_size`, `depth = 0`, `kMaxDepth = 16` (real `VEHC` trees
reach depth 5):

1. Reject (`false`) if `depth > 16`, `span < 16`, `base + span > buf_size`, or
   `u32_le(buf + base) != "CHNK"`.
2. Read `total = u32_le(buf + base + 4)`, `count = u32_le(buf + base + 8)`,
   `version = u32_le(buf + base + 12)`.
3. Reject if `(version & 0x80000000) != 0` (LZW-compressed CHNK), `total < 16`, `total > span`,
   or `table_end = 16 + count * 16 > total` (using 64-bit arithmetic).
   - Note: for the root `VEHC`, `total == chnk.size <= unpacked_size`; any trailing entry name
     and alignment padding in `[total, unpacked_size)` are left untouched.
4. Initialize per-container locals `cur_stride = 0`, `cur_index_size = 0`.
5. For each entry `j = 0 .. count - 1` in entry-table order (`ChnkEntry` at `base + 16 + 16*j`):
   - Reject if `(e.size > 0 && e.offset < table_end)` (prevents overlapping the entry table) or
     `e.offset + e.size > total` (64-bit arithmetic).
   - Let `at = base + e.offset`.
   - **Dispatch known leaf tags BEFORE checking `"CHNK"` magic** so a filtered `VXDT`/`IXDT`
     leaf whose first 4 bytes happen to equal `"CHNK"` is never misclassified as a nested CHNK:
     - `VXHD`: if `e.size >= 16`, `cur_stride = u32_le(buf + at + 12)`.
     - `IXHD`: if `e.size >= 16`, `cur_index_size = u32_le(buf + at + 12)`.
     - `DXTC`: apply `split2` to `[buf + at, buf + at + e.size)`.
     - `VXDT`: let `stride = cur_stride` (if `0`, fall back to the first valid `VXHD` sibling
       with `size >= 16` in the same container); apply `bshuf_d8` with `stride`.
     - `IXDT`: let `index_size = cur_index_size` (if `0`, fall back to the first valid `IXHD`
       sibling with `size >= 16` in the same container); apply `delta16_zz_bs` with `index_size`.
     - Any other tag: if `e.size >= 16 && u32_le(buf + at) == "CHNK"`, recurse at
       `(at, e.size, depth + 1)`.

### 2.2 `DXTC` leaf transform (`split2`)

- **Gate:** `size >= 128` and `payload[0..4] == "DDS "`. Let `fourcc = payload[84..88]`,
  `body = payload + 128`, `body_len = size - 128`. If `body_len == 0`, leave untouched.
- **`"DXT1"` (BC1, 8 bytes/block):** If `body_len % 8 == 0`, let `n = body_len / 8`:
  - **Forward:** pack 2 contiguous planes `[ep(4n) | ix(4n)]`:
    - `ep[4*i .. 4*i+3] = block[i][0..3]` (endpoints)
    - `ix[4*i .. 4*i+3] = block[i][4..7]` (2-bit colour indices)
  - **Inverse:** interleave `ep[4*i..4*i+3]` and `ix[4*i..4*i+3]` back into `block[i][0..7]`.
- **`"DXT5"` (BC3, 16 bytes/block):** If `body_len % 16 == 0`, let `n = body_len / 16`:
  - **Forward:** pack 4 contiguous planes `[a_ep(2n) | a_ix(6n) | c_ep(4n) | c_ix(4n)]`:
    - `a_ep[2*i .. 2*i+1] = block[i][0..1]` (alpha endpoints)
    - `a_ix[6*i .. 6*i+5] = block[i][2..7]` (3-bit alpha indices)
    - `c_ep[4*i .. 4*i+3] = block[i][8..11]` (colour endpoints)
    - `c_ix[4*i .. 4*i+3] = block[i][12..15]` (2-bit colour indices)
  - **Inverse:** interleave the 4 planes back into `block[i][0..15]`.
- **Other FourCCs or non-multiple lengths:** leave untouched.

### 2.3 `VXDT` leaf transform (`bshuf_d8`)

- **Header source:** sibling `VXHD` chunk (`{u64 uid, u32 vertex_count, u32 stride}`,
  `src/dsfforza/formats/vehicle_mesh.py`); `stride` is `u32_le` at `VXHD + 12`.
- **Gate:** `2 <= stride <= 256` and `size > 0` and `size % stride == 0`. Let `n = size / stride`.
- **Forward:**
  1. Transpose `(n, stride) -> (stride, n)`: `lane[k][i] = raw[i * stride + k]`.
  2. Wrapping byte delta within each lane `k = 0 .. stride - 1`:
     - `out[k * n + 0] = lane[k][0]`
     - `out[k * n + i] = (lane[k][i] - lane[k][i - 1]) & 0xFF` for `i = 1 .. n - 1`.
- **Inverse:**
  1. Wrapping byte prefix sum mod 256 per lane `k`: `lane[k][i] = (lane[k][i - 1] + in[k * n + i]) & 0xFF`.
  2. Untranspose `(stride, n) -> (n, stride)`: `raw[i * stride + k] = lane[k][i]`.
- **Missing `VXHD`, out-of-range stride, or non-multiple length:** leave untouched.

### 2.4 `IXDT` leaf transform (`delta16_zz_bs`)

- **Header source:** sibling `IXHD` chunk (`{u64 uid, u32 index_count, u32 index_size, u64 ?}`,
  `src/dsfforza/formats/vehicle_mesh.py`); `index_size` is `u32_le` at `IXHD + 12`.
- **Gate:** `index_size == 2` and `size > 0` and `size % 2 == 0`. Let `n = size / 2`.
- **Forward:**
  - `prev = 0` (`u16`). For `i = 0 .. n - 1`:
    - `v = u16_le(raw[2*i .. 2*i+1])`
    - `d = i16(u16(v - prev))` (wrapping 16-bit signed delta), `prev = v`
    - `z = u16((u16(d) << 1) ^ u16(d >> 15))` (16-bit ZigZag)
    - `lo[i] = z & 0xFF`, `hi[i] = z >> 8`
  - Output `[lo[0..n-1] | hi[0..n-1]]`.
- **Inverse:**
  - `prev = 0` (`u16`). For `i = 0 .. n - 1`:
    - `z = lo[i] | (hi[i] << 8)`
    - `d = u16((z >> 1) ^ u16(0u - (z & 1u)))`
    - `prev = u16(prev + d)`
    - Write `u16_le(prev)` to `raw[2*i .. 2*i+1]`.
- **Other `index_size`, missing `IXHD`, or odd length:** leave untouched.

## 3. `dsfcars.asi` implementation notes

- **Vendored decoder:** `tools/asi/src/zstddeclib.c` is upstream Zstandard v1.5.7 single-file
  decompressor (dual BSD-3 / GPLv2, amalgamated via upstream
  `build/single_file_libs/combine.py -r ../../lib -x legacy/zstd_legacy.h -o zstddeclib.c zstddeclib-in.c`
  with `ZSTD_LEGACY_SUPPORT=0`, `ZSTD_STRIP_ERROR_STRINGS`, `ZSTD_DISABLE_ASM=1`). Compiled
  with `/Gy /O2 /Oy- /MT /GS-` so `/OPT:REF` strips unused streaming/dictionary entry points.
- **Memory footprint & scratch reuse:** `g_zstd_dctx` takes ~96 KiB (lazily allocated once and
  reused across reads under `g_comp_lock`). Once `ZSTD_decompressDCtx` finishes writing into the
  caller's spool buffer, `g_comp_buf` (which already stages the compressed VEHC input) is reused
  immediately as the `F1` unfilter leaf scratch buffer (`ensure_comp_buf`), growing only if a
  single filtered leaf exceeds the largest compressed VEHC seen so far (up to ~5.3 MiB for a
  2048×2048 DXT5 mip chain) instead of keeping a second leaf-scratch buffer resident.
- **Slicing-by-8 CRC-32:** `tools/asi/src/deflate.cpp` replaces the byte-at-a-time loop with a
  thread-safe, lazily initialized 8×256 slicing-by-8 table (`8 KiB` in `.bss`, `0 B` on disk).

## 4. Verification (PR 1 of `#1312`)

- **PE size delta (`tools/asi/build.ps1`, MSVC 2022 x86-32 `/O2 /Oy-`):** `815,104` B ->
  `865,280` B (**`+50,176` B / `+49.0 KiB`**), zero compiler warnings.
- **Offline ASI test suite (`tools/asi/build.ps1 -Test`):** 0 failures across all modes
  (`changed sites`, `DSF Enhanced guard`, `normal`), including slicing-by-8 `crc32_ieee`
  exhaustive alignment/length/multi-MiB tests, `F1` unfilter unit & malformed-CHNK tests, and
  end-to-end `pkg_open`/`pkg_read` tests for codecs 1, 2, and 3.
- **Real-car x86-32 cross-verification (`offline.exe --dsfz-check`, 9 cars / 27 `VEHC`s across
  FH4, FM4, FH1; 5-run median total decode + unfilter + CRC-32):** 100% bit-exact match on all
  81 decodes (`codec = 1`, `2`, `3`, `Zstd-12`, `window_log = 25`):

| Car | Plain | `c1` (DEFLATE-6) | `c2` (Zstd-12) | `c3` (`F1` + Zstd-12) | `c3` vs `c1` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `forza.fh4.BMW_M4GTS_16` | 21.55 MiB | 5.75 MiB (142.4 ms) | 5.76 MiB (58.6 ms) | 3.52 MiB (75.6 ms) | `-38.8%` |
| `forza.fh4.FER_812Superfast_18` | 20.33 MiB | 5.80 MiB (128.6 ms) | 5.63 MiB (68.7 ms) | 3.56 MiB (73.6 ms) | `-38.7%` |
| `forza.fh4.JAG_IPACE_18` | 18.66 MiB | 4.50 MiB (104.9 ms) | 4.29 MiB (49.2 ms) | 2.53 MiB (64.4 ms) | `-43.9%` |
| `forza.fh1.AST_V12Zagato_12` | 20.60 MiB | 3.54 MiB (94.3 ms) | 3.36 MiB (38.2 ms) | 2.34 MiB (55.5 ms) | `-34.0%` |
| `forza.fh1.AST_Virage_12` | 19.39 MiB | 3.56 MiB (84.8 ms) | 3.42 MiB (38.0 ms) | 2.42 MiB (54.6 ms) | `-31.9%` |
| `forza.fh1.AUD_A4Avant_04` | 10.53 MiB | 0.91 MiB (32.3 ms) | 0.72 MiB (16.2 ms) | 0.61 MiB (20.4 ms) | `-33.2%` |
| `forza.fm4.ACU_15_ARX01b_08` | 23.38 MiB | 3.37 MiB (88.9 ms) | 3.14 MiB (39.1 ms) | 2.20 MiB (48.8 ms) | `-34.6%` |
| `forza.fm4.ACU_26_ARX01b_08` | 22.80 MiB | 3.20 MiB (146.2 ms) | 2.99 MiB (42.3 ms) | 2.05 MiB (50.4 ms) | `-36.0%` |
| `forza.fm4.ACU_66_ARX01b_08` | 23.38 MiB | 3.31 MiB (95.6 ms) | 3.07 MiB (44.1 ms) | 2.13 MiB (58.3 ms) | `-35.6%` |
| **Total (9 cars / 27 `VEHC`s)** | **180.61 MiB** | **33.94 MiB (918.0 ms)** | **32.39 MiB (394.4 ms)** | **21.36 MiB (496.6 ms)** | **`-37.1%`** |
