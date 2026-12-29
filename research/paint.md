# Xbox factory base texture cache (#1209, confirmed-static)

[Factory artwork and palette order](forza-materials.md#factory-artwork-and-palette-order-1209-phases-1-and-2-confirmed-static)
describes the finish identity, stripe join and one-sheet limit. The live
default selection and source finish deduplication landed in `aa85e3e4`.
The additional step here is keeping the other originals and applying the
same selection to a cache that already contains them.

## Source and prediction

In each game's `gamedb.slt` (merged database for FM4 DLC), join
`Data_Car.Id = Combo_Colors.Ordinal` by car and order by `Combo_Colors.Sequence`.
The first row has sequence 1 on all 722 cached sources. Deduplicate trimmed,
case-folded `BaseTexture` stems in that order. For each stem, look for
`<stem>.xds` and `<stem>_LOD0.xds` in that car's ZIP directory. For example,
FH1 ordinal 1397 predicts `nodamage_darkGrey` on the Agera even when the
plain member is present.

For FH1 ordinal 1530 (`TOY_RAV4Sport_04`), sequences 1–9 name plain and
10–18 name silver trim. The ZIP contains both mains and only plain LOD0.
The car has `IsSelectable=0` and a [traffic cockpit](cockpit.md#placeholder-cockpits-on-a-same-vehicle-host).
There is no second cockpit sheet to extract. Keep the converter's plain
LOD0 fallback for the silver main. This is a port fallback based on the
available members. Xbox runtime loading of the unselectable cockpit has
not been verified.

## Cache contract

For multi-base cars, `port_car.extract_car` keeps the original members
under `base_textures/` in lower case. The files at the car root retain
the canonical names all consumers use, including the original ZIP spelling
where available. Each ZIP member is decompressed once. The stamp records
the requested ordered stems in `factory_bases`, the members actually
extracted in `files`, and the chosen pair in `variants` as before.
Missing listed files trigger a live refresh. A member absent from the ZIP
does not cause retries. Single-base cars need no duplicate sheets.

Cache-only conversion also accepts loose named sheets at the car root.
It binds the selected paths in memory for the duration of one conversion.
Paint uses the selected main member's identity. An unavailable override
leaves that canonical file and its recorded identity in use. Concurrent
conversions never write the cached sheets or stamp. Copy the
whole car folder, including `source.json` and `base_textures/`, to carry
all variants to another builder. Palette changes still share the selected
pair until phase 3.

## Checks

The local 722 folders cover 721 media names, with `LAM_MiuraP400_67` on
both discs. The 721-folder offline mirror has the same 53 multi-base cars
(21 FH1 and 32 FM4). Comparing ZIP CRCs against plain or first sorted
fallback gives the [same 16 changed pairs](forza-materials.md#roster-check-against-33bfe4a5)
and 706 unchanged sources. Compared with the live selection in `0ee5a18b`,
zero default pairs change. Of the local folders, only `AH_3000_65` and
`CHE_BelAir_57` still had the old pair at survey time.

In `out/all-bases`, all 154 referenced mains and 153 available LOD0
originals matched the ZIP member sizes and CRCs. Keeping those copies
adds 1,082,277,468 bytes across the roster. The extra files stay in the
extraction cache and do not add texture slots to DSF packages.
