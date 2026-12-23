# FH4 scene skeletons

Confirmed-static on stock Steam 1.478.564.0. The Dash modelbin gives a
flattened bind matrix. A hand track gives a local pose that can already
differ from bind at time zero. The independent parent chain and inverse
bind are in the player ZIP's `scene/*_skeleton.gr2`. This reader has no
importer callers. Motion, calibration and visibility remain open in
[#924](https://github.com/xob0t/driversf-forza/issues/924) and
[#1007](https://github.com/xob0t/driversf-forza/issues/1007).

## Format and provenance

`formats/bitknit2.py` implements the stream from the public
[BitKnit2 format description](https://github.com/carbonenginejs/runtime/blob/7007beb1339c04659f4a3f279d33e06d17d5c7a3/docs/resource/formats/bitknit2.md).
This supplies the word order, state initialization, adaptive cumulative
frequencies, distance cache, literal predictor and match lengths. The
container and the narrower acceptance rules below come from the FH4
files. No DLL or game runtime is involved.

* All 759 files use LE64 version 7, tag `0x80000039`, root in data
  section 0 at byte 0, root type in section 6. CRC32 covers bytes
  104 through EOF. Eight 44-byte descriptors at 104 end at byte 456.
  Only sections 0 and 6 have payloads, both codec 4. The two payloads
  precede the two relocation tables in that order. Each table has a u32
  encoded length, its own compressed stream, then padding to four bytes.
  Decode 12 bytes per relocation, three little-endian u32s giving source
  pointer offset, target section and destination. Pointers occupy eight
  bytes on four-byte boundaries. Type targets align to 44 bytes.
* Each stream starts with the word `0x75B1`. Only the two coding states
  restart at a coded quantum. The public description requires at least
  one terminal state of 65536. Both end there in all 3,118 coded quanta
  here and this reader requires both. Section payloads can include one
  final zero word for alignment. Raw blocks are supported for whole words.
* 82 data streams cross 64 KiB. In 61 the last match of the first
  quantum writes across the boundary. For instance MAZ_RX7_97 copies
  12 bytes at 65528 in a 66036-byte output. Finish that match, check
  termination and resume at 65540. Bound writes by the declared expanded
  size. Cutting the match at 65536 would lose four bytes. All surveyed
  streams fit in one or two quanta.
* The embedded member definitions use the same
  [LE64 layout](forza-animation.md#from-the-archive-to-a-pose) as the
  older games. Follow member name at +4, nested type at +12 and array
  width at +20. Check names, kinds and widths for FileInfo, ArtToolInfo,
  Model, Skeleton and Bone. The single model at FileInfo +96 references
  the single skeleton at +48. Model +16 is InitialPlacement. Skeleton
  +8 is an array of 164-byte bones with signed parent at +8, local
  transform at +12 and inverse world at +80. The first bone, model and
  skeleton share the name `GrannyRootBone`. Each other bone references
  an earlier parent. Reuse the GR2 basis, quaternion, scale and inverse
  matrix conventions in `formats/forza_gr2.py`.

## Reproduction and independent checks

Run `uv run python -m tests fh4_skeleton` for the synthetic vectors.
For source checks use one Idle job pool slot and the 759 player ZIPs
from the [gauge survey](fh4-gauges.md). Read the single scene skeleton
member of each ZIP. For example, with `blob` holding its bytes and
`name` the exact track name, such as `boneSpeed`, the lookup is

```python
from dsfforza.formats.fh4_skeleton import read_skeleton

scene = read_skeleton(blob)
hand = scene.bones[name]
bind = hand.parent_world @ hand.local
check = bind @ hand.inverse_world
```

Matrices act on columns in art space. Follow `hand.parent` by name until
`None`. The root's parent matrix is identity. Across 68,114 bones and
1,315,649 fixups the largest absolute component of `check - I` was
7.229e-5 or less, and 9.013e-7 or less on the driven hands. These are
measurements, with no fitted acceptance threshold. The hierarchy and
matrices matched the [earlier inventory](https://github.com/xob0t/driversf-forza/issues/924#issuecomment-7988830133).
That prototype used the same format description. There is no independent
byte-for-byte decoder comparison.

For a separate geometry check, repeat the automatic binding selection
in [stock verification](fh4-gauges.md#stock-verification). It gives
259 speed and 333 tach channels on 399 cars. Match the unique clip
group containing the hand and check its name against the model. No
matching group animates an ancestor. Group and model placements are
identity. Skeleton and clip share basis B = diag(1,1,-1,1). Let P be
`scene.placement`, H be `hand.parent_world`, K be `hand.inverse_world`
and G(t) the local clip sample. For each indexed Dash hand vertex v
compare the following two column-vector predictions, with M the
separately read Dash modelbin bind in the reflected frame.

```text
B P H G(t) K inverse(P) inverse(B) v
B P H G(t) inverse(B) inverse(M) v
```

Sample 33 evenly spaced inputs from zero through the selected GSF
maximum, evaluating the equation or identity remap before sampling the
track. For 82,328 vertices the largest difference per coordinate was
0.000303 mm. Substituting the local bind for G(t) in the first line
reproduced v within 0.000261 mm. On the 037 separate speed and tach
spindle parents supply the pivots even with zero local translations.
On the [Nova](https://github.com/xob0t/driversf-forza/issues/1007#issuecomment-7988843847)
the speed first key differs from bind by 133.8834 degrees. The parent
rotation is identity. A hierarchy alone cannot fix that initial pose
or represent the full clip with one DSF axis.

On one Idle slot, summing parse calls excluding ZIP reads took 44.1 s
wall, 30.4 s CPU for 759 files. The 399 driven cars took 23.7 s wall,
16.2 s CPU, median 46.0 ms and p90 110.3 ms wall per file under load.
Local logs are in `out/skeleton` (`preflight.log`, `cross.log`,
`reader.jsonl`, `hands.jsonl`, `verify.log`).

## Limits

The standalone API raises `ValueError` for unsupported layouts and
malformed streams or hierarchy records. Reader budgets are 4 MiB input,
1 MiB per expanded stream, 4096 bones and 1024 bytes per name. These are
resource guards. The checks cover the hierarchy and its schema, leaving
unrelated extended data uninterpreted. Other placements, bases, codecs
and rigs with moving ancestors need separate validation. A future caller
should read once per car on demand and preserve the existing path on
missing, ambiguous or unsupported input. The raw clip reader is separate.
