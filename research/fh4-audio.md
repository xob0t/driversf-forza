# FH4 car audio references

Steam 1.478.564.0, 2026-12-22. Confirmed-static unless marked otherwise.
The input is the local media/audio tree and the 759 player scenes from
[the fleet trial](fh4-import.md#fleet-trial). This survey does not change
the converter. DSF still supplies the installed cars' handling and audio.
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

The two float fields are consistent with start and span. The last engine
pair (5560, 14440) sums to the EngineRPM maximum of 20000. This is a
hypothesis. Both exhaust events span the same parameter range. A stock
selection still needs the event routing, pitch and gain controls and
a runtime check. No choice is made from filenames or RPM alone.

Local reports under out/fh4-database are player-audio.csv, banks.csv,
pg-event-links.csv, pg-parameters.csv, rpm-layers.csv and rx7-audio-check.csv.
See #924 for the remaining sound, powertrain and tyre work.
