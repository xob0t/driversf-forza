# A 2048-car package roster

The installed package manager has 2048 free model IDs on the stock PC 1.04
archive. IDs start at 1. Of 1..2200, 150 belong to the stock archive and two
(622, 623) are reserved for Felony Rework. The previous range 1..999 gave 847.
Other mods and removed packages' reserved IDs reduce the available count.
This is the simultaneous **selectable** roster. The number of different
vehicles resident in the world is still governed by vehicle slots and
streaming budgets.

## Installed model ID and spool keys (confirmed-static)

The stock `dngvehicles.sp` has 453 root entries. Its `SSIC/NONR/SSLP`
has 450 records, in three kinds per base ID. Every key equals
`base + 1000 * kind`. The matching 450 VSCT rows retain the base ID.
In particular key 1266 was already the interior of stock car 266.

In Driver.exe 1.04, `005A7FC0` skips a request when byte `this+1E`
is set. Otherwise it writes the 32-bit ID at +8, two 16-bit keys at
+10/+12 (ID + 1000 at `005A7FCA`, ID + 2000 at `005A7FD3`), and zero
at +18. `005A809D` and `005A819D` request the variant keys. The base ID
lookup `0086C5B0` masks it with `0xFFF` at `0086C5C9`.

With any installed ID above 999, the ASI includes `005A7FC0` in the
byte-checked package hook group. It uses the full 12-bit base namespace
as the stride, 4096. The copied SSLP gives stock and added cars the same
three disjoint ranges. The highest key is 10392, within the 16-bit fields.
All stock rows must have a matching kind in 0..2 and the original 1000
stride. On failure to extend the root or publish the copy, requests keep
the original stride. A roster entirely below 1000 leaves the request
function untouched.

Each car adds three root records, for 6597 total at capacity under the
16384-entry plugin limit. The existing reader rewrites VSVH, VO3D, SPID,
UPVH and VSCT at load time. Portable package builder IDs and standalone
merged archives continue to use 1..999. The manager requires
`archive.roster_2k` to assign or enable an installed ID above 999.

## Garage and saves

The garage scan, sort keys, card window, traffic arrays, save lists and
bit arrays share a 2201-element index domain. The default INI walks
`0..max_id-1` with `max_id=2201`. A group has room for the entire roster.
The default 120 makers, overflow grouping and 19 visible cards in a large
group are unchanged. Lua reads the list limit from the active plugin.
The [existing save format](asi.md#save-compatibility-the-side-file) has
16-bit IDs already. The DSFG v1 side file can now hold up to 2201 entries.
Back up this file before downgrading, as older plugins ignore high IDs and
reject files with more than 1000 entries.

## Picture lookup (confirmed-static)

Stock `gui.sp` contains 921 UIDL rows. `00494A00` initializes six maps
at `[engine+198]+150`, stride `106C8`. The node area starts at +10,
the buckets at +E110. The allocator at `008CCAA0` uses a recycled node
or advances the pointer at +0 by 24 bytes without an end check. Thus 2400
inline nodes permit just 1479 additional keys. At `00494714`, the sole
call to `00494950`, the plugin redirects the bump pointer at the boundary
to the corresponding map's extra nodes. The bucket chains, duplicate
lookup and unload reset at `004947BC` stay intact. This reserves
6 x 2048 x 24 = 294912 bytes. A mismatched call site keeps the original
2400-entry limit.

## Verification

The mapped 1.04 offline suite (`tools/asi/build.ps1 -Test`) runs the real
UIDL insert and duplicate lookup for 2969 keys on maps 0 and 5, checks
requests for 266/1/1000/1266/2200 against the extended SSLP, and checks a
changed request site, missing root extension and inconsistent stock row.
It also exercises 2078 cars under one maker, flags and ownership at 2200,
and the 2201 boundary. The Python and Lua tests exercise allocation and
capability refusal, 2048 selectable cars, glyph and picture planning,
and a full-size side file.

The isolated VM runs use a local stress overlay. Its `cars.txt` gives
every free ID a package entry, with five real package files reused across
the 2048 slots. The overlay supplies one distinct picture key per slot
and 64 groups of 32 added cars. This exercises the actual table sizes and UI.
It does not establish that 2048 distinct source conversions exist or
that their individual assets all work.

- `vm2-20261222-201424` (confirmed-runtime). The plugin reported 2048
  loaded packages, 450 + 6144 rows in each of SSLP and VSCT, and 921 +
  2048 picture keys on maps 5 and 2. Lua reported 2048 selectable cars.
  Probed IDs 1, 1000, 1266, 2200, then stock 266. Each reached player
  control and cockpit view. The save test set IDs 999/1000/1266/2200.
  `savecheck` found unlocked, owned, new, driven and Take a Ride for all
  four in the side file.
- `vm2-20261222-202000` (confirmed-runtime). Loaded the first run's
  save and checked all four IDs before further writes. Unlocked, owned,
  new and driven were true for each. Loaded 64 maker and 2048 plate
  glyphs on ten extra pages and 2048 distinct picture keys. In the
  isolated guest, set unlocked and owned for the registered package IDs.
  Read back 2048 loaded, 2048 selectable and 2048 owned. The actual
  vehicles screen showed 2188/2188 owned (`menu-01.png`, 140 stock).
  The saved profile contained all 2048 flag pairs, 153 in the stock
  range and 1895 in the side file. No additional ID appeared in the
  stock owned list. The input profile already had 15 values outside
  the expected range in that list, unchanged after both runs.
- `vm2-20261222-203158` (confirmed-runtime). Loaded the second run's
  1895-entry side file. With the test setters disabled and
  `writeProfile=false`, the game still reported 2048 of 2048 added
  IDs unlocked and owned. The stress test put IDs 2169..2200 under
  the first stock maker for navigation. This group showed 34/34 owned.
  `menu-01.png` showed the 2188/2188 total and ID 2200 with its Nissan
  picture. Moved right 21 times to ID 2179, left to 2180, selected it
  on the Drive screen (`menu-25.png`) and left the garage in its BMW
  (`menu-28.png`). The test deliberately reused the BMW badge and plate
  across all glyph codes.
