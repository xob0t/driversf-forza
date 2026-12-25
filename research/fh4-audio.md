# FH4 car audio references

Steam 1.478.564.0, 2026-12-22. Confirmed-static unless marked otherwise.
The input is the local media/audio tree and the 759 player scenes from
[the fleet trial](fh4-import.md#fleet-trial). The converter uses the
direct EngineRPM instruments when the full stock database is available.
For DSF's playback path see [engine sound](engine-sound.md).

## From scene to event

Use the CarScene media name and ordinal from the inventory. Compare
names case-insensitively. The XML files below live in media/audio/cars.

* CarEngineEventMapping.xml contains 539 Engine elements with distinct
  mediaName values. Of the 759 scenes, 525 have an explicit row. The
  engineName field names 206 distinct PG banks. There are 40 identity
  mappings and 485 references to another name. Keep a single hop. For
  example LAM_LP7504SV_16 names LAM_Veneno_13, which has its own PG bank
  and separately points to LAM_LP7004_12. LOT_Eleven_56 also has its own
  bank and a different engineName. The survey retains both references.
* Across all 316 PG_<name>.bank files under media/audio/fmodopus/x64,
  every file has exactly one EVTB named event:/Master/Cars/<name> in
  MasterBank.strings.bank. All 525 XML references pass this check. A
  further 232 scenes without an XML row have their own named event.
  This confirms an event exists for each of 757 cars. It does not
  establish which event the game selects at runtime. AUS_FX4_Stories_64
  and FOR_TransitSSV_Stories_11 have neither reference.
* CarEventMapping.xml supplies Forzavista paths. Of 885 Car rows,
  BMW_E36M3_97 occurs at both 382 and 2671. Use ordinal as a cross-check.
  751 player ordinals occur, 746 have the same friendlyName after
  trimming whitespace and ignoring case. Keep the engine lookup separate.
* The 202 individual PhysicsModulation XML files include 199 player
  media names. Read CamshaftRPMScalar.StockMaxRPM only for that name.
  Among 60 non-identity engineName pairs with both XML files, 50 have
  different values. ACU_RSXTypeS_02 specifies 7900, its audio reference
  ACU_IntegraR_01 specifies 7500. MAZ_RX7_97 specifies 7500 while
  MAZ_RX7_90 points to its sound and has no scalar file of its own.
  This field belongs to the audio modulation. It cannot establish a
  physics rev limiter or the printed tachometer endpoint.
* 174 player rows have a GranularEngine child. Its granularBank values
  name 60 installed GS banks. Engine, Exhaust, Intake, InternalL and
  InternalR name 870 references to 169 distinct enginesynth/pc ZIPs.
  All exist. Python zipfile rejected 12 central directories affecting
  42 cars. The others listed 3,827 entries with method 22. Only archive
  directory information was surveyed. No granular samples were tested.

## FMOD event and wave references

Offsets below are from the start of each named chunk's payload. Read
little-endian integers. In these banks RIFF type FEV contains FMT and
LIST PROJ. Walk nested LIST chunks by their u32 payload sizes, skipping
a pad byte after odd sizes. Compare the 16-byte IDs in file order.

1. MasterBank.strings.bank has a PROJ/STDT payload. At offset 4 the
   low 16 bits shifted right by one give 7,295 nodes, each eight bytes
   starting at 8. Each has a u24 suffix offset, a byte for the initial
   character, a u24 reference and a byte for the child count. From node
   zero traverse that many consecutive children starting at the reference.
   With no children the reference indexes an ID. Concatenate the NUL-ended
   suffixes on the path, skipping offset 0xffffff. At 58,368 the analogous
   count gives 4,805 IDs of 16 bytes starting at 58,372. The suffix bytes
   start at 135,256. All 4,805 IDs and paths are unique. The 316 exact
   filename-to-event matches above check this interpretation.
2. For every PG bank, look up EVIS/EVIT/EVIB +16 in EVTS/EVNT/EVTB +0.
   Of 4,720 references, 1,798 resolve locally and 2,922 resolve to 557
   distinct events in GLB_CarSource.bank and GLB_CarSourceCU.bank.
   Each reference resolves in exactly one of the two groups. All shared
   targets also have names in STDT. PG_MAZ_RX7_97 has six local and
   nine shared references. Counting only its embedded sample misses
   those shared events.
3. In PMLS/PMLO/PMLB the IDs at +16 and +32 refer to PRMS/PARM/PRMB
   and the owning EVTB respectively. PRMB has a u16 name length at +21
   followed by the text. For the populated lists here, u16(+48) >> 1
   entries of u16(+50) = 24 bytes start at +52. Each entry has an
   instrument ID and two floats. The 50-byte lists have no entries.
   Compare the instrument to EVIB +0 in a PG bank or WAIS/WAIT/WAIB +0
   for direct wave instruments in the shared banks.
4. WAIB +16 names WAVS/WAV +0. The u32 at WAV +22 equals its zero-based
   position for every one of the 7,660 and 151 wave records. These
   counts equal the FSB5 stream counts reported by vgmstream-cli -m.
   All 7,989 and 175 WAIB references resolve in their own bank. There
   are 7,047 direct EngineRPM entries. The survey leaves 491 entries
   across all parameters without direct WAIB matches unresolved. It
   does not follow nested instruments. Every PG bank references at
   least one shared event with direct EngineRPM waves.

## RX-7 decode check (offline)

The 1997 RX-7's four shared EngineModules events each have an EngineRPM
entry with floats (0, 20000) in the PG bank. The shared banks give
the following direct EngineRPM wave counts.

| Module | Entries |
| --- | ---: |
| 2RT2_FCRX7_Engine | 9 |
| 2N1_RR1200_Intake | 6 |
| 2RT2_FDRX7_Exhaust | 14 |
| 2R3_RX8_Exhaust | 17 |

For each entry, decode GLB_CarSource.bank with vgmstream-cli -p -i -s N,
where N is WAV +22 plus one. Capture stdout as binary. The first engine
entry sorted by the first float gives stream 6429 with 100,864 frames.
The last gives stream 960 with 67,328 frames. All 46 returned nonempty,
distinct 48 kHz PCM buffers. The local check records frame counts and
hashes, without distributing any samples. The RX-7's PG bank alone
reports one stereo FADPCM stream of 94,464 frames.

## EngineRPM intervals and instrument references (confirmed-static)

On both shared banks, walk WAIS/WAIT by WAIB ID. PRPS/PROP beginning
04 00 00 00 04 00 00 00 contains controller IDs at +28 (count at +24
shifted right one, stride at +26). Check CTRL +16 against the WAIB ID,
then join CTRL +32 to CURV +0. In PMLO the CTRO list at +4 ties the
controllers to PMLB +16 and hence PRMB. Each populated CURV here has
u16(+32) >> 1 points at +36 with stride 16, two coordinates, a shape
field and a final zero word.

The independent fade endpoints test the two PMLB floats. Across 7,047
EngineRPM wave bindings all 6,432 rising curves start at the first
float. Of 6,430 falling curves, 6,278 end at the float32 sum of the
two fields, another 151 differ by one float32 step. One
6DT0_T800_Engine endpoint differs by eight steps (2310.5100 versus
2310.5081). The second field by itself matches only 592 ends. Treat the
pair as start and span and retain the actual fade points separately.
6,342 rising and falling pairs within a bank and event share both
coordinates exactly. For the RX-7 engine, stream 6429 fades out from
500 to 1000 RPM as 1272 fades in. The latter fades out from 1474.44
to 1784.09 as 7475 fades in.

For 7,037 of the 7,047 bindings, WAIT/INST +53 identifies EngineRPM
via PRMB and f32(+69) is positive. Four gear references have zero and
six references lack this parameter link. A reference speed is distinct
from the trigger interval. Stream 1272 has 2010 at +69 and its upper
fade ends at 1784.09.

**Offline frequency check.** A twin-rotor engine fires twice per shaft
revolution. Predict the firing frequency from INST +69 times 2/60.
For each of the nine FC engine and fourteen FD exhaust clips above,
remove the first PCM channel's mean, apply a Hann window and find the
strongest local Fourier peak over the whole clip. Compare it with the
nearest harmonic of the prediction. Seven engine and thirteen exhaust
peaks are within one FFT bin. The largest absolute residuals are 0.92
and 4.36 Hz respectively. This supports a recording reference RPM.
It does not establish runtime pitch or the FMOD curve interpolation.

## Throttle routing (confirmed-static)

For an engine module in PG EVIS/EVIT, INST +83 names GBSS/GBUS/GBSB
+0. The next group ID is at GBSB +18. Read GBUS/PRPS/PROP controller
IDs with the same layout, checking CTRL +16 against the group ID.
Use PMLO/CTRO to identify the parameter. Timeline controls have a
separate TMLN/CTRO list. Among 2,200 module-to-control links, 1,226
are Throttle links on 1,221 distinct bank/group pairs across all 316
PG banks. Two links come from the parent level.

The RX-7 exhausts have separate group IDs beginning 91880802 (FD) and
4ffb825b (RX-8) and the same parent beginning 719490f0. Both have the
property ID 28a15bd6f5a6d941b6a1a7c402f329ac. Their two-point Throttle
curves have opposite slopes.

| Event | At 0 | At 1 |
| --- | ---: | ---: |
| 2RT2_FDRX7_Exhaust | -3.65565 | -18.03478 |
| 2R3_RX8_Exhaust | -11.5 | -0.59130 |

The records support two throttle-dependent layers. Neither has a direct
ExhaustUpgradeLevel curve on its group. The exact gain units, shape,
remaining mix controls and in-game sound are still open.
Local evidence under out/fh4-database/installed-only includes
layers.csv, fades.csv, bus-controls.csv and rx7-spectrum.csv.

Local reports under out/fh4-database are player-audio.csv, banks.csv,
pg-event-links.csv, pg-parameters.csv, rpm-layers.csv and rx7-audio-check.csv.
See #924 for the remaining sound, powertrain and tyre work.

## Electric playback events (confirmed-static and offline, 2026-12-23)

Of 759 stock players, exactly four have Data_Car.EngineConfigID 6
(`host_select` layout E). These are exactly the four with a stock
List_UpgradeMotor row and no stock List_UpgradeEngine row. The other
755 have stock engines. All four motors use the direct RPM waves
described below. This route bypasses the separate FH1/FM4 motor
instrument in `engine_sound.build_sound`, including its event cleanup.

DSF's Volt (250) has zero event IDs at VSVH +14, +1C, +24, +28,
+2C, +68, +6C, +70, +74 and +78 (hex). Use the same fields on each
electric template before event remapping, as in
[Electric and hybrid cars](engine-sound.md#electric-and-hybrid-cars-497).
Keep the two loop sets, gear events, HUD switch and timing fields.

In the seven packages in `out/audit/before`, follow +70 and +74
through the bank's Event, Play action and Sound to the embedded WEM.
Both fields reach the same donor pop on each electric car. Decode at
32 kHz using the Wwise IMA reader.

| Player | Template | Pop frames | Pop RMS | Nonzero IDs cleared |
| --- | ---: | ---: | ---: | ---: |
| JAG_IPACE_18 | 206 | 4992 | 0.20934 | 8 |
| RAE_Tachyon_19 | 249 | 6208 | 0.27734 | 6 |
| RIM_Concept2_19 | 249 | 6208 | 0.27734 | 6 |
| VW_94_IDR_18 | 258 | 6208 | 0.27734 | 6 |

In `out/audit/after`, those event references are zero. The pop bytes
remain in SBAK. All seven SBAKs are byte-identical to their prior
versions, as are the complete VSVHs of MAZ_RX7_97, FOR_DuallyHotRod_49
and MER_24_RaceTruck_15. Each motor retains two sets of eight non-silent
loops. The I-PACE full-load preview remains at RMS 0.22400. That sweep
plays the loops alone. The event graph proves a donor clip was reachable,
while whether DSF triggered it on the road still needs an in-game capture.

## DSF conversion (offline)

Resolve the named PG event above and collect its shared EngineModules
references with direct, positive EngineRPM wave references. Group by
the module leaf name (engine, exhaust, intake or _int), excluding
_dec and _offload. Check intake placement against the local exhaust
event as described in “Exhaust routing” below. For a family with
several events, accept only a
unique one with a rising Throttle curve on the group property above.
This selects the RX-8 exhaust on the RX-7. It represents the on-load
source in DSF's loop set. DSF supplies the crossfades and slot mix;
per-wave `WAIT/INST+16` dB trim is applied as `10 ** (db / 20)` (see
“Wave volume trim” below). This path omits FMOD group gains, curve
interpolation, deceleration layers, nested instruments and granular
synthesis.

Decode channel zero of the selected streams with vgmstream-cli as
above and pass the recording reference and interval to the existing
DSF engine sound converter. VSVH +94 uses the lowest selected recording
reference and +98 the stock redline. When the latter reaches or exceeds
the exclusive 15000 limit in the DSF converter, use the highest reference.
The four electric cars reference 0E1_Tesla_Engine, whose 23 recordings
span 1500 to 12180 RPM. Both DSF sets use that one source.

In the 757 buildable cars from out/fh4-systems/audio.json, the only
repeated reference in a selected family is DOD_43_ViperFD_06. Its
10N2_ViperGTS_Exhaust binds stream 829 at 4869 RPM twice, from 2500
to 5500 and from 4350 to 5555.89. Merge overlapping intervals of
the same bank, stream and exact reference before selecting loops.
Reject conflicting recordings at the same integer RPM.

Metadata selection produced 706 engine/exhaust pairs, 45 engine/intake
pairs and the four electric pairs. The two Stories cars named above
keep donor sound because their PG banks are missing. This is a
metadata survey. Offline PCM checks covered all 26 selected RX-7
recordings, 21 Viper FD recordings and the 23 electric recordings.
In out/fh4-systems/rxa/sound/MAZ_RX7_97/report.json DSF template 274
uses 8 of 9 engine loops and 7 of 17 exhaust loops at 818 to 7500 RPM.

The follow-up resolves all 755 pairs of sets in
`out/fh4-systems/sound-ranges.json`. All fall inside the VSVH reference
limits, with 755 distinct Wwise namespaces. Deduplicating by shared bank
and one-based stream gives 3,485 recordings. All decoded through the
production reader to nonempty, non-silent 48 kHz PCM
(`out/fh4-systems/sound-pcm.json`). The 13-second RX-7 Wwise preview
contains 416,000 mono samples at 32 kHz, RMS 0.150 of full scale.
The VM checks establish spooling and driving only. An in-game listening
check and the complete FMOD mix remain open.

## EXH and the stock roster (confirmed-static and offline, 2026-12-23)

One direct EngineRPM module spells exhaust as a separate `EXH` token,
`12N3_Aventador_EXH_accell`. Its 15 references in GLB_CarSource.bank
run from stream 5704 at 800 RPM to 1653 at 8000 RPM. The PG group
property in “Throttle routing” distinguishes its role in two banks.
Read the endpoints as stored, without converting to a gain.

| PG bank | EXH at throttle 0 → 1 | Other exhaust |
| --- | --- | --- |
| LAM_Veneno_13 | −15.03913 → 0 | AventadorPG_Exhaust_OffLoad falls from 0 at 0.00441 to −20.43130 at 1 |
| LAM_LP7004_12 | −2 → −40.5 | LP640_Exhaust rises from −21.62957 to 3.40957 |

Recognize the token alongside `Exhaust` and retain the existing load
selection. The word `accell` alone would pick the wrong layer in the
second bank. CarEngineEventMapping.xml sends LAM_LP7504SV_16 (2479)
to the first bank. The other five players, including LAM_Veneno_13
itself, use the second. Only the SV changes. Template 214 set B now
uses 8 of the 15 exhaust recordings in place of 8 of 12 LP640 intake
recordings. Set A keeps the Countach engine. VSVH remains 778..8500.
The 13-second offline sweep has RMS 0.17869 of full scale, previously
0.21298. The LP7004 control's SBAK and VSVH are byte-identical.

The `fh4 stock --all` run in `out/audit/stock` selected 759 of 783
scenes. With PCM decoding deferred, the production plan resolved 525
XML routes and 232 own banks to 757 distinct Wwise namespaces. The two
Stories misses above remain. All plans have both sets and valid VSVH
ranges, with lower endpoints 428..1953 and upper endpoints 2600..12600.
The split-tyre Ford Dually and Mercedes Race Truck both use engine
and exhaust, at 1928..3800 and 800..2700 respectively. The truck's
E63 AMG reference comes directly from XML.

Across the roster the change takes engine/exhaust from 708 to 709,
engine/intake from 45 to 44 and leaves the four electric pairs.
Of 3,485 distinct (bank, stream) pairs, 12 leave and 15 join. All
3,500 in the union decoded to non-silent 48 kHz channel-zero PCM
(`out/audit/pcm.json`, `exh-streams.json`). The plan survey checks
source selection and playback metadata. On the first ranked usable
template for each plan, `pick_loops` and `retune` assigned 11,931
slots. At each integer RPM from idle through redline, at least one
player crossfade had positive weight on every car. Set B alone had
zero weight over part of the range on ten cars (`out/audit/curves.json`).
This tests the curve tables before the archive size check. Only
individual controls were converted to Wwise banks
(`out/audit/banks-before`, `banks-exh`). There was no in-game audio
capture.

## Exhaust routing (confirmed-static and offline, 2026-12-23)

Before grouping by parent, count players with one eligible placement
in each family. Compare the first and last values of the Throttle
property in “Throttle routing”. A falling curve alone cannot establish
an off-load trigger.

| Family | Rising | Falling | One point | Two equal values | No matching curve |
| --- | ---: | ---: | ---: | ---: | ---: |
| Engine | 383 | 197 | 64 | 21 | 77 |
| Intake | 731 | 0 | 0 | 0 | 2 |
| Exhaust | 197 | 5 | 0 | 0 | 0 |

The five falling exhausts share one of the 83 banks with a single
eligible exhaust name. In `PG_BEN_ContinentalGTS_13`, grouping by name
alone hides the rising sibling.

**Reconstruct the parent.** Join the PG instrument (EVIB +0) to the
entries of every PMLB, regardless of trigger parameter. Across all
316 PG banks the 23,726 empty lists are 50 bytes and the 3,437
populated lists each have the 24-byte stride described in “FMOD
event and wave references”. All 4,720 EVIB IDs resolve within their
bank to exactly one local EVTB via PMLB +32, even when an instrument
has several triggers. The other 341 instrument IDs match exactly
the set of PG wave instruments (WAIB +0) in their respective banks.

Group all PMLB lists by owner, including empty lists. Resolve
PMLB +16 to PRMB. Of the following two parameters, all 315 resolved
car events have both, 314 local exhaust events have
only the first and 315 local engine events have only the second.

* `ExhaustUpgradeLevel` — `47c80c41ada5334f8cb067e26780479e`
* `EngineUpgradeLevel` — `18ff6d9834838f409fa4cba0afe5d5ec`

The calling EVIB's parameter references (count u16(+36) >> 1,
24-byte entries from +40, parameter ID at entry +4) agree with the
parent classification for all 1,263 shared module placements with
direct RPM waves in the 315 routed banks. An OVERRUN sibling occurs on
313 exhaust parents and zero engine parents.

| Placement by leaf name | PG EngineRPM trigger | Any PG trigger | Exhaust parent | Engine parent |
| --- | ---: | ---: | ---: | ---: |
| Eligible exhaust | 544 | 548 | 548 | 0 |
| Engine | 319 | 319 | 0 | 319 |
| Intake | 312 | 312 | 1 | 311 |
| Excluded | 84 | 84 | 84 | 0 |
| Total | 1259 | 1263 | 633 | 630 |

In both `PG_AUD_RS3_11` and `PG_AUD_SportQuattro_83`, the PG
placements of `5T3_S60R_Exhaust_B` and `5T1_S40_Exhaust` have only
a Throttle trigger (0..1.00001). The shared events still have direct
EngineRPM waves. Restrict wave extraction to EngineRPM in the shared
banks. For PG ownership, require agreement across all populated
lists referencing the instrument. Treat an intake placement as
exhaust only when that unique local event has the exhaust parameter
alone of the two. Keep the existing unique rising choice within
each family.

**Bentley.** Parent `b4c34a912cbb0d44a3db016100e45cd4` has triggers
EngineRPM 0..20000 and LOD 0..3.9. Its two module instruments each
have only the full EngineRPM trigger, separate INST +83 groups and a
common parent bus `a6f0e82b…`. Neither has an upgrade split. The
parent also has `OVERRUN_DarkBubly_A`. The VR6 engine and DB9 intake
are on the separate engine parent `53f20c7c…`.

| Module | EVIB prefix | Group prefix | Throttle endpoints (x, y) |
| --- | --- | --- | --- |
| 12T1_Bentley_Intake_Stereo_A | 8ccb19f1 | 8313fd69 | (0, −9) → (1, −3.546955) |
| 6T1_300ZX_Exhaust | 8e6a46e1 | d72ac378 | (0, −8.5) → (0.994835, −36.534779) |

Both modules have direct wave coverage at every integer RPM from
0 through 19999. All 10 Bentley and 12 300ZX recordings decoded to
distinct non-silent 48 kHz PCM. The falling curve supplies no evidence
of a cutoff. DSF plays set B at the first exhaust marker (VSVH +0C,
UPVH role 0x4D). Both emitters share load EQ as described in
[engine sound](engine-sound.md). The converter therefore uses the
rising sibling for set B. This does not reproduce FH4's
layer mix or establish either layer's runtime level.

**Paired check.** Of 759 players, only the five below change sources.
The 709 engine/exhaust, 44 engine/intake and four electric pairs retain
their set types. Both Stories misses remain. All 44 intake fallbacks
retain their exact sources. The five builds keep all eight set A WEMs
and replace all eight set B WEMs. Only VSVH +94 changes, from 1025
to 817 RPM by the lowest-reference rule.

| Player | Stock exhaust level | +98 RPM | SBAK growth (bytes) | Sweep RMS before → after |
| --- | ---: | ---: | ---: | --- |
| BEN_ContinentalGTS_13 | 1 | 6300 | 12768 | 0.170573 → 0.167945 |
| ben_bentayga_16 | 0 | 6300 | 12768 | 0.170573 → 0.167945 |
| BEN_ContinentalGTS_HE_13 | 1 | 6300 | 12768 | 0.170573 → 0.167945 |
| BEN_ContinentalSS_17 | 1 | 6200 | 12768 | 0.153316 → 0.149660 |
| BEN_TurboR_92 | 0 | 4500 | 24112 | 0.164916 → 0.193360 |

Maximum sampled pitch error rises from 3.6 to 4.6 cents on template
279 and 2.0 to 3.7 on template 300 (Turbo R). Reported detune stays
at 0.0 cents. Both sets retain positive crossfade coverage throughout
idle to redline. In `out/audit/singleton-{before,after}`, the RX-7,
LP7504SV and Camaro Z28 '70 controls keep byte-identical SBAK and VSVH.
So do the two other banks using the 300ZX layer, Buick Regal GNX and
Porsche MecanTurbo, in `out/audit/banks-singleton-{before,after}`.
They already select the rising BuickGN and SkylineGT-S respectively.
vgmstream and the WEM reader agreed on all 316 loop decodes across the
ten pairs. Checking ownership across all parameters instead of
EngineRPM alone left the 759 source selections, 757 plans and 11,931
loop assignments unchanged. The 15 standalone SBAK and VSVH pairs
in `out/audit/banks-{ae1feec,joined}` were byte-identical, including
the two Audis, I-PACE and both split-tyre cars. This is offline
verification only.

## Wave volume trim (confirmed-static and offline, 2026-12-25)

In both shared banks, every `WAIT/INST` payload is 123 bytes (7,989 in
`GLB_CarSource.bank`, 175 in `GLB_CarSourceCU.bank`). Bytes `+0..+15`
are zero on all 8,164 records; `+16` is a finite little-endian `float32`
per-wave volume trim in dB (0 NaN or infinite values across all 8,164
records). Its upper bound is `+10.0 dB`, matching FMOD Studio's single
instrument volume slider.

| Bank | All `WAIT/INST` | Direct `EngineRPM` `/EngineModules/` | Non-zero modules | Non-zero waves (+ / −) | dB range |
| --- | ---: | ---: | ---: | ---: | --- |
| `GLB_CarSource.bank` | 7,989 (406 non-zero, −41..+10 dB) | 6,847 | 191 / 576 | 386 (118 / 268) | −41.0..+10.0 |
| `GLB_CarSourceCU.bank` | 175 (16 non-zero, −12..+7 dB) | 129 | 4 / 14 | 7 (1 / 6) | −12.0..+2.0 |

`0E1_Tesla_Engine` (used by all four FH4 EVs: `JAG_IPACE_18`,
`RAE_Tachyon_19`, `RIM_Concept2_19`, `VW_94_IDR_18`) stores all 23
waves at similar PCM loudness (`−11.41` to `−10.82 dBFS` across the
lowest five streams) and relies on `WAIT/INST+16 = −35.0 dB` on its
lowest wave (`stream 6651`, `1500 RPM`, `0..2001`) while the other 22
waves sit at `0.0 dB`. Hardcoding `volume = 1.0` boosted the idle floor
of all four EVs by `+35 dB`. Combustion modules carry per-wave trim as
well (e.g. `8N3_ElCamino_Engine` `−5/−4/−2 dB`, `8N3_ElCamino_Exhaust`
`−6 dB`, `8N3_Camaro_Exhaust` `−5 dB`, `5T3_RS3PG_Exhaust_Acc`
`−4/−3 dB`, `6N3_R32_EngineStereo` down to `−41 dB`, and up to
`+10 dB` on quiet low-RPM waves).

**Duplicate wave merge (`DOD_43_ViperFD_06`).** In
`10N2_ViperGTS_Exhaust`, `stream 829` (`4869 RPM`) is bound twice: once
on the main track (`group 8e60424b`, `4350..5555.89`, full crossfade
curves, `0.0 dB`, shared with the other ten waves) and once on a
secondary track (`group 4c34045e`, `2500..5500`, no fade curves,
`−4.0 dB`). `fh4_sound._unique_layers` takes `max(prev.volume, layer.volume)`
when merging overlapping bindings of the same stream so the earlier-starting
secondary copy does not clobber the main track's `0.0 dB` level.

**Stock roster census and bank check (offline).** Across the 759 stock
player scenes (`757` resolved audio plans, `11,931` picked template
slots on the first ranked usable template):

* `464` of `757` plans have at least one non-zero `WAIT/INST+16` wave
  in their unique selected modules.
* `435` of `757` plans have at least one non-zero `WAIT/INST+16` wave
  among their picked template slots (`884` of `11,931` slots: `203`
  positive, `681` negative); `322` plans are unchanged.
* Paired bank comparison (unity vs `10 ** (db / 20)`):
  * `JAG_IPACE_18` (template 206, VSVH `1500..12600`): slot 0
    (`1500 RPM`) drops by exact `−35.0 dB` in both sets (`Sound.volume`
    `−0.5 → −35.5 dB` Set A, `+0.5 → −34.5 dB` Set B; effective level
    `−13.49 → −48.49 dB`), reducing 0..1 s idle sweep RMS from
    `0.25552` to `0.00493` (`−34.29 dB`).
  * `CHE_ElCaminoSS_70` (template 164, VSVH `708..6500`): Set A slots
    0..2 (`708 / 1500 / 1996 RPM`) drop by `−5.0 / −4.0 / −2.0 dB` and
    Set B slot 0 (`1996 RPM`) drops by `−6.0 dB`, reducing 0..1 s idle
    sweep RMS from `0.04397` to `0.02246` (`−5.84 dB`) with redline
    hold unchanged (`0.22940`).
  * `MAZ_RX7_97` (template 274, all waves `0.0 dB`): `SBAK`, `VSVH`,
    and sweep RMS (`0.15548`) are byte-identical.
