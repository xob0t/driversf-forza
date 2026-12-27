# Forza Horizon 4 `gamedbRC.slt` and string tables

How Steam Forza Horizon 4 (`1.478.564.0`) protects `media/stripped/gamedbRC.slt`,
how to turn it into a standard SQLite 3 database locally without shipping game
keys in this repository, and how its localized `_&<uint64>` text keys resolve
against `media/stripped/stringtables/EN.zip`.

In a Steam FH4 installation (`$env:FH4_GAME_DIR`), `media/DB/gamedb_temp.slt`
is an empty 0-byte file; the populated database is `media/stripped/gamedbRC.slt`
(`21,105,204` bytes). Opening it directly with SQLite fails because it is
wrapped in two layers: an outer **Arxan TransformIT (TFIT)** white-box AES-CBC
+ CMAC container and an inner **`ObfuscationStream`** CRC-32 XOR layer.

## File layout (confirmed-static)

`gamedbRC.slt` uses the Forza Horizon TFIT container layout (36-byte header
followed by chunked encrypted blocks):

| Offset | Size | Type | Field |
| --- | --- | --- | --- |
| `0x00` | 16 | `u8[16]` | `base_iv` (initial CBC IV) |
| `0x10` | 4 | `u32` LE | `pad_size` (trailing zero-padding bytes in the final chunk) |
| `0x14` | 16 | `u8[16]` | `header_mac` (TFIT AES-128-CMAC of header integrity struct) |
| `0x24` | `N * 0x20010` | chunks | `N` chunks, each `0x20000` (131,072) ciphertext bytes + 16-byte encrypted chunk CMAC |

For Steam FH4 `1.478.564.0`:

- File size: `21,105,204` bytes (`0x1420A34`).
- `pad_size`: `8,192` bytes (`0x2000`).
- Chunk count: `(21,105,204 - 36) / (0x20000 + 0x10) = 161` exact (remainder 0).
- `data_bytes`: `161 * 0x20000 = 21,102,592` bytes (`0x1420000`).
- Plaintext SQLite size: `data_bytes - pad_size = 21,094,400` bytes
  (`20,600` × 1,024-byte SQLite pages).

### Header authentication

The 24-byte Horizon header integrity buffer signed by `header_mac` is:

```text
u32 LE  data_bytes   (N * 0x20000)
u8[16]  base_iv      (file bytes [0x00, 0x10))
u32 LE  pad_size     (file bytes [0x10, 0x14))
```

Computing TFIT AES-128-CMAC over those 24 bytes with the `GameDB` MAC key
matches `header_mac` at `[0x14, 0x24)`.

## Layer 1: Arxan TransformIT white-box AES (verified offline)

RTTI in `ForzaHorizon4.exe` confirms on disk that the game instantiates
`Crypto::TransformITCryptoProvider<nullkeywrapper, keywrapper_gamedb_decryptionkey, keywrapper_gamedb_mackey>`
inside `Crypto::DecryptionStream`. Because `.text` is Arxan-encrypted on disk
(see below), the round structure and CBC/CMAC framing below are confirmed
end-to-end offline against `media/stripped/gamedbRC.slt` (valid `header_mac`
and `161 / 161` chunk CMACs) together with the unencrypted `.rdata` lookup
tables.

### White-box block cipher

Both decryption (AES-256, 17 rounds) and CMAC (AES-128, 13 rounds) use the
same 16-byte block round structure over 32-bit little-endian lookup tables
`tables[round][state_byte][0..255]` and round keys `keys[round][0..3]`:

- **Rounds `0`, `1`, and `R - 1`** (`rInv`, `r`, `s` — affine maps over GF(2)):
  plain byte order `[0, 1, 2, 3,  4, 5, 6, 7,  8, 9, 10, 11,  12, 13, 14, 15]`.
- **Inner rounds `2 .. R - 2`** (`rij`, `sInv` — nonlinear S-box rounds):
  - Decryption (`R = 17`, inverse ShiftRows):
    `[0, 7, 10, 13,  1, 4, 11, 14,  2, 5, 8, 15,  3, 6, 9, 12]`.
  - CMAC / encryption (`R = 13` / `17`, forward ShiftRows):
    `[0, 5, 10, 15,  3, 4, 9, 14,  2, 7, 8, 13,  1, 6, 11, 12]`.

For each round `r` and output word `w` in `0..3`, with `(a, b, c, d)` taken from
the round's byte order at `w*4 .. w*4+3`:

```text
out_u32[w] = T[r][a][s[a]] ^ T[r][b][s[b]] ^ T[r][c][s[c]] ^ T[r][d][s[d]] ^ K[r][w]
```

The four `out_u32` words replace the 16-byte state `s` in little-endian order.
Each cipher instance uses 84 unique 1 KiB lookup tables (48 affine for
`rInv[16]`, `r[16]`, `s[16]`, and 36 nonlinear for `rij[20]`, `sInv[16]`)
mapped into the `17 * 16 = 272` decryption slots or `13 * 16 = 208` CMAC slots.

### Chunk CBC decryption and CMAC verification

Initialize `prev = base_iv`. For each chunk `b` in `0 .. N - 1`:

1. Read `0x20000` ciphertext bytes and decrypt them in 16-byte AES-CBC blocks
   using the 17-round decryption cipher, updating `prev` to each ciphertext
   block as usual. Call the decrypted `0x20000`-byte buffer `blk`.
2. Read the trailing 16-byte encrypted MAC block `ct_mac` and decrypt it with
   the same continuing CBC state (`stored_mac = Dec(ct_mac) ^ prev`), then set
   `prev = ct_mac`. Because CBC chains continuously across both the data and
   the encrypted MAC, `ct_mac` becomes the IV for chunk `b + 1`.
3. Compute RFC 4493 CMAC over the full `0x20000`-byte `blk` (still obfuscated,
   and including the trailing zero padding on the final chunk) using the
   13-round MAC cipher (`K1` / `K2` via 128-bit left shift with polynomial
   `0x87`, ISO/IEC 9797-1 method 2 `0x80` padding for non-multiple lengths such
   as the 24-byte header). It must equal `stored_mac`.

## Layer 2: `ObfuscationStream` (verified offline)

After Layer 1 decrypts each `0x20000`-byte chunk `blk` at plaintext byte offset
`offset = b * 0x20000`, `Crypto::ObfuscationStream<keywrapper_gamedb_obfuscationseed>`
(RTTI confirmed-static in `.rdata`; stream recurrence verified offline against
the full decrypted SQLite image) XORs every 4-byte little-endian word with a
custom CRC-32 stream:

```python
step = (seed + (seed + 1) * (offset // 4)) & 0xFFFFFFFF
inc = (seed + 1) & 0xFFFFFFFF
for i in range(0, len(blk), 4):
    h = custom_crc32(step)
    blk[i + 0] ^= h & 0xFF
    blk[i + 1] ^= (h >> 8) & 0xFF
    blk[i + 2] ^= (h >> 16) & 0xFF
    blk[i + 3] ^= (h >> 24) & 0xFF
    step = (step + inc) & 0xFFFFFFFF
```

Finally, write `0x20000` bytes for chunks `0 .. N - 2` and `0x20000 - pad_size`
bytes for the final chunk `N - 1`.

### Signed-`char` lookup underflow in `CustomCRC32` (table adjacency confirmed-static, indexing verified offline)

`custom_crc32(value)` hashes the 4 little-endian bytes of `value` with the
standard IEEE 802.3 CRC-32 polynomial `0xEDB88320`, mapping each byte through a
256-byte lowercase ASCII table first:

```python
res = 0xFFFFFFFF
for shift in (0, 8, 16, 24):
    b = (value >> shift) & 0xFF
    res = (res >> 8) ^ crc32_table[(res ^ crc_map[b]) & 0xFF]
return (~res) & 0xFFFFFFFF
```

In FH4 (and earlier ForzaTech titles through FM6 Apex / FH3 / FM7), the C++
indexing into `lowerAsciiTable` does not cast the byte to `uint8_t`, so values
`0x80..0xFF` sign-extend to `-128..-1` and read **before** `lowerAsciiTable`.

In `ForzaHorizon4.exe` (`1.478.564.0`), the two tables are contiguous on disk
in `.data` (half-open RVA ranges `[start, end)`):

- `.data` RVA `[0x7479EB0, 0x747A2B0)` (1,024 bytes): standard `0xEDB88320`
  CRC-32 lookup table (`crc32_table[0..255]`, `u32` LE).
- `.data` RVA `[0x747A2B0, 0x747A3B0)` (256 bytes): `lowerAsciiTable`
  (`0x00..0xFF` with ASCII `A-Z` mapped to `a-z`).

Because the two arrays are contiguous, negative indices `-128..-1` land at
`.data` RVA `[0x747A230, 0x747A2B0)`, which is literally `crc32_table[224..255]`
in little-endian byte order. Therefore the effective 256-byte `crc_map` has no
hidden state:

- `crc_map[0..127]` = ASCII `0x00..0x7F` with `0x41..0x5A` mapped to `0x61..0x7A`.
- `crc_map[128..255]` = `struct.pack("<32I", *crc32_table[224:256])`.

## Binary evidence in `ForzaHorizon4.exe` (confirmed-static)

Inspected on Steam `ForzaHorizon4.exe` (`FileVersion 1.478.564.0`, PE timestamp
`0x655E0821`, size `159,507,456` bytes, image base `0x140000000`).

### Unencrypted on disk (`.rdata` and `.data`)

1. **RTTI and vtables** in `.rdata`:

   | Class | Vtable RVA | Key methods (RVA) |
   | --- | --- | --- |
   | `keywrapper_gamedb_decryptionkey` | `0x5362AC0` | `0x2B79AD0`, `0x2B79AF0` |
   | `keywrapper_gamedb_mackey` | `0x5362AD8` | `0x2B79AE0`, `0x2B79B00` |
   | `Crypto::TransformITCryptoProvider<nullkeywrapper, keywrapper_gamedb_decryptionkey, keywrapper_gamedb_mackey>` | `0x5363AA8` | `0x2B64450`..`0x2B677B0` |
   | `keywrapper_gamedb_obfuscationseed` | `0x5560620` | `0x3394520`, `0x3394530` |
   | `Crypto::ObfuscationStream<keywrapper_gamedb_obfuscationseed>` | `0x55614D8` | `0x33814D0`..`0x376FE20` |
   | `Crypto::CryptoStream` | `0x5CE7490` | — |
   | `Crypto::DecryptionStream` | `0x5CE7960` | — |

2. **All three 84-table TFIT white-box arrays** sit verbatim in `.rdata`, each
   preceded by an 80-byte (`0x50`) context header containing the block-cipher
   function pointer (at `+0x20`), direction flag (`+0x30`), and `TFIT_key` size
   (`+0x40`):

   | Context | Header RVA | Cipher fn VA | Dir | Key size | 84 × 1 KiB tables RVA `[start, end)` | Affine / Nonlinear |
   | --- | --- | --- | --- | --- | --- | --- |
   | CMAC (`iCMAC`) | `0x54B2700` | `0x142FDEB80` | `0` | `0x100` | `[0x54B2750, 0x54C7750)` | 48 / 36 |
   | Encrypt (`iAES`) | `0x54C7A30` | `0x142FEBE00` | `0` | `0x140` | `[0x54C7A80, 0x54DCA80)` | 48 / 36 |
   | Decrypt (`iAES`) | `0x54DCA80` | `0x142FF1E00` | `1` | `0x140` | `[0x54DCAD0, 0x54F1AD0)` | 48 / 36 |

   All 252 tables (`84 * 3`) match the FH4 TFIT table pool byte-for-byte.

3. **`ObfuscationStream` tables** in `.data`: CRC-32 table at `0x7479EB0` and
   `lowerAsciiTable` at `0x747A2B0` (above).

### Encrypted on disk (Arxan GuardIT `.text`)

Section 0 (`.text`, RVA `[0x1000, 0x4BB8200)`) is encrypted on disk (entropy
~7.98 across 1,208 of 1,211 64 KiB blocks) and unpacked at startup by the Arxan
stub entered from the PE entry point (`RVA 0x2C7717C`, `sub rsp, 0x28; call
0x14304DD09`). Consequently, the following items are **not** present in
plaintext in the on-disk `.exe`:

- The 17 × 16 decryption and 13 × 16 CMAC table-index schedules compiled into
  `0x142FF1E00` and `0x142FDEB80`.
- The 272-byte decryption round keys (`TFIT_key + [0x10, 0x120)`, returned by
  `keywrapper_gamedb_decryptionkey` vtable slot 0 at `0x142B79AD0`).
- The 208-byte MAC round keys (`TFIT_key + [0x10, 0xE0)`, returned by
  `keywrapper_gamedb_mackey` vtable slot 0 at `0x142B79AE0`).
- The 4-byte `uint32_t` obfuscation seed (returned by
  `keywrapper_gamedb_obfuscationseed` vtable slot 0 at `0x143394520`).

Scanning the entire on-disk `ForzaHorizon4.exe` for any 8-byte slice of the
decryption or MAC round keys or the 4-byte seed (LE or BE) returns zero hits.

## Built-in automatic decryption

Both the Python library and the browser Web Builder now ship clean-room
implementations of the TFIT + `ObfuscationStream` decryptor documented above,
reading the shared 173,004-byte FH4 GameDB key/table blob in
`src/dsfforza/formats/fh4_gamedb_keys.bin` (whose 84-table decrypt and CMAC
pools match `ForzaHorizon4.exe` `.rdata` at `0x54DCAD0` and `0x54B2750`
byte-for-byte, and whose round keys, table schedules, and seed follow community
ForzaTech research in `DVS-code/Forza-Crypto-Tool` and
`Doliman100/ForzaTech-crypto-tool`):

- **Python (`src/dsfforza/formats/fh4_gamedb_crypto.py`):** `fh4_db.connect()`
  and `web/worker_py.py` automatically detect an encrypted `gamedbRC.slt` via
  its TFIT header CMAC, decrypt and verify all chunk CMACs, and cache the
  plaintext SQLite output locally.
- **Web Builder (`web/fh4-crypto.js`, `web/worker.js`):** selecting an FH4
  folder picks up `media/stripped/gamedbRC.slt` automatically, decrypts it in
  pure JavaScript (~1.8 s on 21 MB), and caches `/repo/out/db/fh4_gamedb.slt`
  in OPFS across sessions and parallel build workers.

## Obtaining a standalone SQLite export manually

To produce a local unencrypted copy (for example `out/db/fh4_gamedb.sqlite`)
from an installed Steam FH4 copy without touching the game directory:

1. **Using an external ForzaTech crypto tool:**
   - [DVS-code/Forza-Crypto-Tool](https://github.com/DVS-code/Forza-Crypto-Tool)
     or
     [Doliman100/ForzaTech-crypto-tool](https://github.com/Doliman100/ForzaTech-crypto-tool)
     (the latter requires supplying FH4 keys separately) implements the exact
     TFIT + `ObfuscationStream` pipeline above, detects `FH4 GameDB`
     automatically from the header CMAC, verifies all block MACs, and outputs a
     standard SQLite 3 file.
   - Example (`DVS-code/Forza-Crypto-Tool`):

     ```powershell
     ForzaCryptoTool decrypt "$env:FH4_GAME_DIR\media\stripped\gamedbRC.slt" -o out\db\fh4_gamedb.sqlite
     ```

   - Example (`Doliman100/ForzaTech-crypto-tool`, `-m 1` decrypt is default):

     ```powershell
     CryptoTool.exe -i "$env:FH4_GAME_DIR\media\stripped\gamedbRC.slt" -o out\db\fh4_gamedb.sqlite
     ```

2. **Extracting keys directly from an unpacked local process:**
   - Once Arxan finishes unpacking `.text` in memory, the three keywrapper
     getters (`0x142B79AD0`, `0x142B79AE0`, `0x143394520`) and the two unrolled
     TFIT block functions (`0x142FF1E00`, `0x142FDEB80`) expose the keys and table indices;
     combining them with the on-disk `.rdata` tables (`0x54DCAD0`, `0x54B2750`)
     and `.data` CRC mapping (`0x7479EB0` / `0x747A2B0`) decrypts
     `gamedbRC.slt` offline with the algorithm above.

Note that this workflow is strictly offline and read-only: it never modifies
`media/stripped/gamedbRC.slt` or patches `ForzaHorizon4.exe`.

## Decrypted database verification (confirmed-static, offline export)

Tested on Steam FH4 `1.478.564.0` `media/stripped/gamedbRC.slt`
(`21,105,204` bytes):

- **Crypto verification:** header CMAC valid; `161 / 161` chunk CMACs valid
  (`bad_macs = 0`); output size `21,094,400` bytes.
- **SQLite integrity:** `SQLite format 3\0` header, `PRAGMA page_size = 1024`,
  `PRAGMA page_count = 20600` (`20,600 * 1,024 = 21,094,400` exact), UTF-8,
  `PRAGMA integrity_check` returns `ok`.
- **Schema summary:** 262 tables, 492 indexes, 0 views, 0 triggers.

### Car and stock-upgrade coverage

| Table | Rows | Notes |
| --- | --- | --- |
| `Data_Car` | 783 | 783 distinct `MediaName` values; 1-to-1 match with all 783 car `.zip` archives in `media/cars/` (the 784th archive is `shared.zip`). All 783 rows have positive `FrontTireWidthMM`, `FrontTireAspect`, `FrontWheelDiameterIN`, `RearTireWidthMM`, `RearTireAspect`, `RearWheelDiameterIN`. |
| `List_UpgradeTireCompound` | 4,276 | Exactly 783 rows with `IsStock = 1` (one per `Ordinal`, zero duplicates). Spans 39 distinct stock `TireModelName` values; all `39 / 39` match an installed `media/cars/_library/scene/tires/tire_<name>.zip` case-insensitively. |
| `List_UpgradeCarBody` / `Data_CarBody` | 864 / 864 | Exactly 783 stock rows (`IsStock = 1`, zero duplicates), supplying `ModelWheelbase`, `ModelFrontTrackOuter`, `ModelRearTrackOuter`, `ModelFrontStockRideHeight`, `ModelRearStockRideHeight`. |
| `Data_Engine` / `List_UpgradeEngine` | 785 / 2,318 | Engine mass, configuration, cylinders, aspiration, inertia, boost, stock engine links. |
| `Data_Drivetrain` / `List_UpgradeDrivetrain` | 785 / 1,617 | Drive type, mounting direction, shift system. |
| `Data_Motor` | 4 | Electric motor specs (`RedlineRPM`, `TorqueCurveFullThrottleID`, inertia). |
| `List_TorqueCurve` | 2,141 | `TorqueScale`, `NumTorqueValues`, `v0..vN`. |
| `List_TireCompound` | 46 | Lateral/longitudinal friction scales (tarmac and off-road). |
| `List_CarMake` | 126 | `ID`, `DisplayName`, `ManufacturerCode`, `CountryID`, `IconPath*`. |

### Sample verified stock rows

Joined via `Data_Car.Id = List_UpgradeTireCompound.Ordinal` (`IsStock = 1`) and
`Data_Car.Id = List_UpgradeCarBody.Ordinal` (`IsStock = 1`) with
`List_UpgradeCarBody.CarBodyID = Data_CarBody.Id`:

| `Id` | `Year` | `MediaName` | Front tyre | Rear tyre | `TireModelName` | `ModelWheelbase` / Front / Rear outer track (m) |
| --- | --- | --- | --- | --- | --- | --- |
| 424 | 1997 | `MAZ_RX7_97` | `225/50R16` | `225/50R16` | `a` | `2.392394` / `1.718321` / `1.688321` |
| 1110 | 1994 | `MAZ_Miata_94` | `185/60R14` | `185/60R14` | `a` | `2.265907` / `1.6016` / `1.6016` |
| 423 | 1990 | `MAZ_RX7_90` | `205/55R16` | `205/55R16` | `a` | `2.43` / `1.653531` / `1.62531` |
| 2267 | 2016 | `MAZ_MX5_16` | `205/45R17` | `205/45R17` | `a` | `2.314` / `1.7` / `1.705` |
| 302 | 2004 | `HON_CivicR_04` | `205/45R17` | `205/45R17` | `a` | `2.560457` / `1.663162` / `1.663162` |
| 363 | 1998 | `SUB_Impreza22b_98` | `235/40R17` | `235/40R17` | `a` | `2.52` / `1.738118` / `1.748651` |
| 3086 | 2018 | `TG_TrackTor_18` | `285/45R17` | `495/85R20` | `OW_offroadMT` | `2.724` / `1.993` / `2.57` |
| 2412 | 1957 | `BMW_Isetta_62` | `115/95R10` | `115/95R10` | `whiteWall` | `1.5` / `1.3` / `0.6` |
| 3407 | 1957 | `NSH_MetropolitanHW_57` | `165/95R16` | `165/95R16` | `OW_whiteWall` | `2.197` / `1.715` / `1.789` |
| 2563 | 1972 | `REL_SupervanIII_72` | `140/90R13` | `140/90R13` | `vintageRace` | `1.93` / `0.146` / `1.325` |

Note that `Data_Car` stores wheel diameters in `FrontWheelDiameterIN` and
`RearWheelDiameterIN` (matching FH1/FM4). For `MAZ_RX7_97`, the stock compound
is `a` (`tire_a.zip`), whereas the standalone prototype in #924 used `c`
explicitly.

## Resolving `_&<uint64>` strings via `stringtables/EN.zip` (confirmed-static)

`Data_Car.MakeName`, `Data_Car.DisplayName`, `Data_Car.ModelShort`, and
`List_CarMake.DisplayName` store localized references of the form `_&<uint64>`
(for example `_&4847093598730242616` for `MAZ_RX7_97` `DisplayName`).

The string tables live in `media/stripped/stringtables/EN.zip` (and sibling
locale ZIPs). Unlike `gamedbRC.slt`, `EN.zip` is a **standard unencrypted
Deflate ZIP** (`compress_type = 8`) containing 179 `.str` files including
`Data_Car.str` and `List_CarMake.str`.

### FH4 `.str` binary layout

FH4 `.str` files do **not** use the Xbox 360 `LSB2` format parsed by
`dsfforza.formats.forza_strings`. Their little-endian layout (matching
`_ref/ForzaTech-extraction-tools/patterns/str.hexpat`) is:

```text
u8[2]   version             (0x00, 0x04)
char[128] table_name        (null-padded ASCII, e.g. "Data_Car")
u16     list_count          (2)
u32[list_count] list_offsets (absolute file offsets)
```

Each list at `list_offsets[i]` has:

```text
u32     total_size          (count * 8 + buffer_size; excludes this 12-byte header)
u32     buffer_size         (UTF-16LE text buffer size in bytes)
u32     count               (number of entries)
{ u32 hash, u32 byte_offset }[count]   (byte_offset is relative to utf16le_buffer)
u8[buffer_size] utf16le_buffer         (null-terminated UTF-16LE strings)
```

For example, in `Data_Car.str`, list 0 starts at `0x8C` with `count = 1,566`,
`buffer_size = 44,580`, and `total_size = 1,566 * 8 + 44,580 = 57,108`, so
list 1 begins immediately after at `0x8C + 12 + 57,108 = 0xDFAC`. Unlike Xbox
360 `LSB2` (where `dsfforza.formats.forza_strings` multiplies offsets by 2 as
UTF-16 code units), FH4 `byte_offset` is already in bytes.

List `0` holds the localized text (for example `'RX-7'`, `'Mazda RX-7 ’97'`,
`'Mazda'`); list `1` holds the symbolic string IDs (`'IDS_DisplayName_424'`,
`'IDS_ModelShort_424'`).

### 64-bit key hash

Each `_&<N>` value packs two 32-bit hashes:

```python
table_hash = N >> 32
string_hash = N & 0xFFFFFFFF
```

Unlike FH1/FM4's 16-bit lower-cased `forza_strings.str_hash`, FH4 uses a
**case-sensitive** 32-bit rotate-left-7 XOR hash starting at `0xFFFFFFFF`:

```python
def fh4_str_hash(text: str) -> int:
    v = 0xFFFFFFFF
    for ch in text:
        v ^= ord(ch)
        v = ((v << 7) | (v >> 25)) & 0xFFFFFFFF
    return v
```

Verified examples:

- `fh4_str_hash("Data_Car") == 0x434455F2`
- `fh4_str_hash("List_CarMake") == 0x788FB611`
- `fh4_str_hash("IDS_DisplayName_424") == 0x7162CA38` -> `'RX-7'`
- `fh4_str_hash("IDS_ModelShort_424") == 0xFDB3AA56` -> `'Mazda RX-7 ’97'`
- `fh4_str_hash("IDS_DisplayName_2267") == 0xD16587B8` -> `'MX-5'`

Resolving `MakeName`, `DisplayName`, and `ModelShort` against `Data_Car.str`
and `List_CarMake.str` from `EN.zip` succeeds on **783 / 783** `Data_Car` rows
with zero missing entries.
