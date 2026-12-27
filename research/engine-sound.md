# Engine sound: giving ports their own Forza engine

Updated 2026-12-27. See “FM4 listener balance” (#497) and “Dynamic full-load RPM gain” (#571).

Can a ported car sound like its Forza self instead of borrowing a vanilla
DSF car's engine? Yes. Forza's engine loops can be swapped into a vanilla
DSF bank. For electric and hybrid cars the converter also builds motor
voices from the shared Forza event. `port_car`/`port_batch` do this by
default (section "In the build"). The 721-car source survey found four
host fallbacks and one missing hybrid motor. All five now pass offline.
In-game listening for these cars remains open (#497).

Evidence levels as in `dngvehicles.md`: confirmed-static (code or file
read), offline-checked (surveys of the vanilla fleet or the Forza files,
and what our tools produce and check), hypothesis. Nothing here is
confirmed-runtime yet.

Tools:
- `src/dsfforza/formats/wwise_bank.py`: Wwise v48 bank parser, rebuilder and IMA ADPCM codec.
- `src/dsfforza/convert/engine_sound.py`: Forza to DSF conversion and the archive step.
- `src/dsfforza/convert/electric_sound.py`: ElectricEngine event and DSF motor voices.
- `src/dsfforza/formats/forza_audio.py`: Forza FSB, ET and HT access.
- `tools/ghidra/DecompileRange.java`.

## DSF side

### Bank and loading (confirmed-static)

- `NONR/VSRT` holds `VSVH` (0x9C), `SBAK` (a Wwise bank) and on 19 cars `GRBK`.
- **Version:** `FUN_00c60e70` rejects any bank whose BKHD version isn't 0x30 (48). That is about Wwise 2010.x/2011.1; no SDK version string is linked. Every bank in `WWiseDefault.pck` is v48 too.
- **Loading:** `FUN_0084bf30` / `FUN_0084beb0` call `AK::SoundEngine::LoadBank(ptr, size)` from memory, asynchronously, in place in the spool buffer. The pointer must be 16-byte aligned and the size at least 0x18. The bank ID is read from BKHD.
- **Failure mode:** if the load fails, `FUN_0048f780` leaves the car silent.
- **No hard-coded bank contents:** the code never looks up object or media IDs inside a vehicle bank. It only posts the event IDs stored in VSVH and sets global RTPC, switch and state IDs.

### IDs are global (offline-checked)

Across the 150 vanilla banks:
- 3582 HIRC IDs and 617 media IDs; 3113 of the HIRC IDs appear in more than one bank.
- Yet an ID never has different content in two banks.
- There are only 46 distinct engine media sets. For example, the Stratos 217 and the 370Z 299 carry the 227 370Z's objects and media under their own bank IDs.

"Same content" holds byte for byte once three things are masked: references
to the bank's own ID (a Sound's file ID, a Play action's bank), a Sound's
media offset in its bank file, and an ActorMixer's children list (each bank
lists only its own children of a shared mixer). With those masked, 0 of the
fleet's shared IDs differ (offline-checked; `engine_sound._content`, the lint's rule for
banks that are not ours).

This is ordinary Wwise: objects and media are indexed by ID across all loaded banks. So a modified bank must not reuse its host's IDs. If the host car's bank loads first, its objects and media would be the ones played (hypothesis based on the SDK's behaviour; the vanilla data is consistent with it).

### Media (confirmed-static, offline-checked)

- Every embedded media in every vanilla vehicle bank is RIFF format 0x0002, Wwise IMA ADPCM:
  - mono, 32 kHz;
  - 0x24-byte blocks of 64 samples: s16 first sample, u8 step index, then 63 nibbles, low nibble first;
  - chunks are `fmt`, `JUNK`, `data`.
- The decoder in `wwise_bank.py` uses the (2n+1)·step/8 form and matches vgmstream sample for sample on vanilla media.
- Loops are whole-file (`Loop = 0`, infinite), so each loop must be a whole number of 64-sample blocks.

### 370Z bank (227), the template (confirmed-static)

Run `wwise_bank.py tree out/sound/vanilla/227/SBAK.bin --curves`. The bank holds 17 media (285 KB), a 37 KB HIRC and 177 objects.

- **Set A**, event at VSVH+04 → switch `audio_mode` (player/challenger) → state `cameratype` → layer containers: 8 loops at 921, 1728, 2085, 2729, 3526, 4429, 5274 and 6051 rpm.
- **Set B**, VSVH+0C: 8 different loops at 921, 1509, 2097, 2715, 3333, 4278, 5123 and 6051.
- Per Sound in a set:
  - a pitch RTPC on `vehicle_rpm` (0x9C4D0121) = 1200·log2(rpm / R), sampled at 13 fixed x (0, 94, 188, 375, 750, 1125, 1500, 2250, 3000, 4500, 6000, 9000, 12000) and joined linearly (Wwise curve shape 4). R is 902, 1696, 2058, 2704, 3458, 4414, 5220, 6042 for set A; the rpms listed above (921, 1728, ...) are where the straight segments cross 0 cents;
  - a layer crossfade on `vehicle_rpm`: Sine up from the previous loop's R, SineRecip down to the next one's, peaking at the loop's own R; the first slot full below its R, the last full above it. VSVH+94/+98 (902/6042) are the first and last R.
- AI (mode 1) uses a 4-loop subset with wide crossfades.
- Both sets carry identical `vehicle_engineload` curves (params 1, 6 and 11, `-90.22 -> 0.0` in `dB_96_3` = `-24 -> 0 dB`, driving `AKPLUGINID_PARAMETRICEQ` `0x690003` Bands 1/2/3 Gain; "Volume mixing (#571)"). So **there is no on-load/off-load pair**; the two sets are two microphone positions.
- The 17th media is a 0.2 s backfire pop (VSVH+70/74).
- Shared sounds (whine, tyres, wind, tone generators) reference media in other banks.
- Fleet: of the 131 sample banks, 93 have 8+8 loops, 10 7+7, 10 8+7 and 9 7+8
  (`out/cache/sound/vanilla-banks.json`). Five more count 8+14 or 15+15 because
  their sets also hold idle grains, and four have no rpm loop sets ("In the
  build", 2.).

### VSVH (confirmed-static unless marked)

| Offset | Meaning |
|---|---|
| +00 | spool ID |
| +04 / +08 | play / stop of set A, on emitter A |
| +0C / +10 | play / stop of set B, on emitter B |
| +14..+2C | throttle-hysteresis events (threshold 0.1) |
| +3C / +40 | gear up / down |
| +4C | engine type → global switch `0x24B047F7` `sw_engine_type` (below) |
| +60..+74, +84..+90 | backfire / pop events and their timer |
| +94 / +98 | the bank's rpm range |

All event IDs live in the vehicle's own bank, so a VSVH must stay paired with its SBAK.
On all 150 vanilla cars every non-zero value at +04, +08, +0C, +10, +14, +1C,
+24, +28, +2C, +34..+48, +54..+5C and +68..+78 is an Event of the car's own
bank, and no other field ever is (offline-checked; `engine_sound.EVENT_FIELDS`, checked
by the lint).

**Engine type, VSVH+4C (confirmed-static, offline-checked).** `0x550300` reads +4C,
subtracts 1 and indexes a 10-entry jump table; anything out of range
(including 0) gives v8:

| +4C | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | other |
|---|---|---|---|---|---|---|---|---|---|---|---|
| state | v6 | v8 | v10 | v12 | vr6 | h4 | h6 | il4 | il5 | il5 (not il6) | v8 |

Vanilla values (engine from `vehicleStats` `Cylinders`; the 150 banks in
`out/cache/sound/vanilla-banks.json`): 2 on 86 cars (67 V8s, 9 V12s, 4 I6s,
3 V10s, a W12, a V6 and an I5); 1 on 14 (9 V6s, 4 I6s, a V8); 8 on 13 (11
I4s, an I2, an I5); 10 on 7 (6 I6s, which therefore get il5, and one
without an entry); 3 and 5 on three cars each, 6 on one; 0 on 23 (granular
and silent ones included). No vanilla car uses 4, 7 or 9. Reflections' own values are loose. The switch is
used only by four Switch containers in the `HUD` bank of `WWiseDefault.pck`
(none in any vehicle bank). Each picks one of three plugin-source Sounds
(tone generators) whose frequency follows `vehicle_rpm` linearly up to
200, 250 or 300 Hz at 12000 rpm, with volume on `vehicle_engineload`:

- 200 Hz (1 × crank frequency): v8, h4, il4;
- 250 Hz (1.25 ×): il5, v10;
- 300 Hz (1.5 ×): v6, vr6, h6, v12, il6.

That is half the firing frequency of a 4-, 5- and 6-cylinder engine: a
low rumble tone matched to the cylinder count. The granular engine has its
own copy of the table at `0x547B00` (index 0..9 = v8, h4, h6, il4, il5, il6,
v10, v12, v6, vr6). Effect in game not heard yet.

**rpm path** (confirmed-static; decompiles in `out/ghidra/snd10`, `snd3`, `snd-noise`):
1. `FUN_008B2370` (called once, at `0x0087324E`) fills the 200-byte sound record. +0x20 is
   `(rpm + p596·(rpm²/p42 − rpm)) · (1 + 0.1·noise)`. rpm is the engine's (`FUN_008C27D0` on
   vehicle+0xE0, i.e. vehicle+0x174); 0.1 is `DAT_00F3F27C`; the noise is `FUN_008BB7C0`, one
   octave of gradient noise over a table filled at run time. Driven wheels in contact then divide
   it by the mean of 1 + p597·(wheel speed − speed). p596 is read nowhere else (`handling.md`).
2. `FUN_00552920` (called once, at `0x00553B8B`) normalises n = (+0x20 − p40)/(p42 − p40) and
   sends `vehicle_rpm` = max(VSVH+94, VSVH+94 + n·(VSVH+98 − VSVH+94)) to both emitters
   (`FUN_0053DDC0` on +0xC4 and +0xFC). The value is multiplied by
   1 + (1 − rec+0xB0)·(2·rand − 1)·0.05 (`DAT_00DD6974`), where rec+0xB0 is `FUN_008BBDE0`'s 1.0, or 0.8
   (`DAT_00DD6870`) while vehicle+0xD84 is above 0.9: ±1% at most. The mapping is used only when
   0 < +94 < 5000 and 0 < +98 < 15000 (both `FUN_00552920` and the state-3 path `FUN_00554230`,
   which uses the same mapping without the floor, explicitly test `+94 != 0` and `+98 != 0`;
   writing `0` at `+94` skips the mapping and sends raw shaped physics RPM directly to Wwise).
3. The engine drives itself up to p42·(1 + p364), where its torque reaches 0 (`FUN_008C3CF0`,
   `research/handling.md`).

So a port's p40/p42 never have to match its sound host. VO3D p596 and p597 (slip scaling of throttle) are audio parameters; p605/p606 are not (they are the speedometer range, `research/cockpit.md`).

**Other RTPCs:**
- `vehicle_engineload`: throttle, rising over about 10 updates and dropping at once. It is pushed to 1 below 1.1·p40 and is 0 off-throttle.
- `vehicle_speed`, `vehicle_gear`, `vehicle_damage`, plus listener distance and approach.

**Emitters:**
- A sits at the engine marker (UPVH role 0x51); if that is behind the origin, 1 m forward with switch `rear`.
- B sits at the first exhaust marker (role 0x4D).
- In-car cameras place them around the listener.

So **set A = engine, set B = exhaust**.

### Granular cars (confirmed-static)

On the 19 granular cars, `GRBK` drives the game's own granular synth. It feeds Wwise through an Audio Input plugin, and only for local players; AI cars get no granular voice.

Layout (`FUN_00547800`):
- version 10..50, rpm values, engine type;
- two sets of {loops < 20, grains ≤ 600}, each grain {bytes, samples ≤ 22050, s16, u32 grain rpm, IMA ADPCM data, high nibble first}.

## Forza side (confirmed-static; `src/dsfforza/formats/forza_audio.py`)

**Where the banks are.** Engine banks are shared per engine recording, not per car: `media/audio/cars/Engines/Soundbanks/LOD1/<code>_<name>_{EngAmb,Exh,Int}.fsb`.
- FH1: 943 banks, 207 MB.
- FM4 disc 1: 359 banks, 79 MB.
- FM4 packs: 68 more banks.

**Car to bank:**
1. `EngineTuning.zip/<car>_ET.xml` gives idle, redline and, per emission and upgrade level, an HT file.
2. `HarmonicTuning.zip/<x>_HT.xml` gives the bank and one `<Loop rpm_min rpm_sample rpm_max volume>` per subsong.
3. The mapping resolves for 146/175 FH1 cars, 277/312 FM4 disc 1 cars and 179/188 pack cars. The misses are mostly race cars with `NA.xml` at L0. (Counted 2026-10-23, not rechecked. The build takes another emission when one is `NA.xml`, and since #37 the other game's ET file or the same model's, so 571 of 573 cars get a Forza sound.)

### FM4 DLC cars (confirmed-static; offline-checked 2026-11-04)

The 176 cars of the user's 15 FM4 DLC car packs (`research/forza-sources.md`, "FM4 DLC
packs"). The survey scripts were in the #457 PR's scratch folder and are not kept.

**Where their files are.**
- ET: all 176 `<car>_ET.xml` are loose in the car's own pack, in its inner zip
  `Media/DLCZips/<N>_pri_65.zip` under `media/audio/cars/Engines/EngineTuning/`. None is in
  disc 1's `enginetuning.zip`. The packs also re-ship 7 disc cars' ETs (MAS_GranSport_06,
  FOR_FocusSVT_03, ...), byte-identical to the disc's.
- HT: loose in the same inner zip under `HarmonicTuning/` (354 files over the 15 packs).
- Banks: loose package files `Media/DLCZips/<N>_pri_65/Media/audio/cars/Engines/Soundbanks/LOD1/*.fsb`
  (186 over the packs). The 29 that share a name with a disc bank are byte-identical to it,
  and no bank name has two contents across the packs.
- The inner zips use method 21 (LZX), like the disc zips. Disc 2's four packs hold no audio
  in their inner zips.
- FM4 disc 1 has the folders `Media/audio/cars/Engines/enginetuning/`, `harmonictuning/` and
  `Media/audio/cars/CarModelTuning/` next to its zips, each with a `dummy.txt` ("dummy for
  folder structure"). Those are the paths the pack's loose files sit under. Read statically,
  the game reads one tuning folder that the disc zip and the packs' loose files both go into.

**The packs rely on the disc.** At L0, 374 of the DLC cars' HT references resolve in their
own pack and 152 only on the disc. Of the banks, 220 come from the own pack and 303 from the
disc only. 59 cars take every bank from the disc and 80 mix both. No car names an HT or bank
that is only in another pack.

**VFS mount priority and collision resolution (confirmed-static, FM4 `default.xex`, #495).**
All audio tuning opens (`CarModelTuning`, `EngineTuning`, `HarmonicTuning` at
`0x82a82330..0x82a82658` via `VFS::OpenFile` `0x829604a0`) and engine soundbank path lookups
(`0x82a82794..0x82a827ac` via `VFS::ResolvePhysicalPath` `0x829686b0`) go through
`VFS::ResolveMount` (`0x82968318`, vtable `0x82017e4c` `+0xcc`):

- **Mount comparator and sort (`0x8296d0a0` → `0x8296b2e8`, comparator `0x82960b00`):**
  Each 0x24-byte mount entry stores `(uint32 priority, IFileSystem* fs, std::string mountPoint)`.
  `0x82960b00` computes `subfc`/`subfe`/`clrlwi` on `(a.priority, b.priority)` =
  `(uint32)a.priority > (uint32)b.priority` with **no secondary tie-breaker**. `0x8296b2e8` is
  Dinkumware `std::sort` (unstable IntroSort: quicksort partition `0x8296a230` above 32 items,
  heapsort fallback `0x82969368`/`0x8296a9a8`, insertion sort `0x829693e0` at ≤ 32). Higher
  priority sorts first.
- **First-match lookup (`0x82968318`):** scans the sorted mount vector linearly from index 0
  (highest priority), checks `_strnicmp(path, mountPoint, len) == 0` (`0x829684c4`), strips
  `mountPoint`, and returns immediately on the first mount where `fs->FileExists(relPath)`
  (`vtable+0x54`, `0x82968588`) is true. Mount-point prefix length is not ranked.
- **Retail mount priorities:**
  - `Config::SetDefaults` (`0x823e7a10`, vtable `0x8200ed8c+0x00`, called via
    `0x826d142c..0x826d1434` → `0x8293eea0` → `0x8293ee20`): sets `findzips` (`+0xb0b`) = `0`
    and `zipprioritybias` (`+0xb0c`) = **`50`** (`0x32` at `0x823e7db4`/`0x823e7df4`; only
    overridden by `GAME:\cmdline.txt`, absent on retail disc 1).
  - `InitVFS` (`0x8240be20`, called at `0x826d1448`): mounts loose `game:\` at priority **`100`**
    (`0x64` at `0x8240bee4`), `cache:\` at **`50`** (`0x32` at `0x8240bfc0`), and if present
    `update:\media.zip` at `"game:\media\"` with priority **`10000`** (`0x2710` at `0x82400d80`).
  - Disc zips (`0x824253f0`, called at `0x826d14d4`): with `findzips == 0`, reads
    `game:\media\zipmanifest.xml` (`0x82d5cd0c` → `0x8200e9c8`) and adds `zipprioritybias` (`+50`
    at `0x82425900`) to each manifest priority (unless `_pri_<N>` overrides it). On disc 1,
    `enginetuning.zip`, `harmonictuning.zip` and `carmodeltuning.zip` have manifest priority `95`
    → **`145`** (and even without bias, `95 > 65`); disc 1 car and stringtable zips have `80` →
    **`130`**.
  - DLC packages (`0x8242ef30`, called via `0x826d1340`): enumerates marketplace STFS packages via
    `XContentCreateEnumerator` (`0x82757a18`) / `XEnumerate` (`0x82758e88`) in `0x8242b498`
    (storage/FATX enumeration order, deduplicated by `<N>.puboffer`, not sorted), parses
    `zipmount.xml` (`0x8242b8b0`), and mounts every `media\dlczips\*` entry containing `_pri_<N>`
    at `atoi(N)` (`0x8242f334`, **no `zipprioritybias` added**; default mount `"game:\"` at
    `0x8242f444`), calling `Mount` with `bSortNow = 1` (`0x8242f4c4`) after each entry.
  - Across all 16 FM4 DLC packs and all 4 disc 2 packs, every car pack main zip
    (`<N>_pri_65.zip`) and loose audio directory (`<N>_pri_65/`) mounts at priority **`65`**
    (omitted from `zipmount.xml`). Only non-engine overrides (`StringTables_pri_171..25039.zip`,
    `cameras_pri_25026..25039.zip`, `CarModelTuning_pri_25034..25035.zip`, etc.) carry higher
    priorities (`171..25039 > 10000 > 145 > 130 > 100 > 65`).
- **Full collision survey (offline-checked 2026-12-21 across FM4 disc 1, disc 2, and all 16 DLC
  packs):**
  - `_ET.xml`: 677 unique / 684 copies (501 disc 1, 0 disc 2, 183 DLC): 7 shared names, **0
    differing**.
  - `_HT.xml`: 1,123 unique / 1,185 copies (832 disc 1, 0 disc 2, 353 DLC): 52 shared names,
    **4 differing**:
    - `12T1_Bently_Exh_HT.xml` and `12T1_Bently_Int_HT.xml` (disc 1 `harmonictuning.zip` pri `145`
      vs ALMS `29_pri_65.zip` pri `65`): **disc 1 wins (`145 > 65`)**; ALMS's copies are shadowed
      in retail FM4 even when ALMS is the only DLC installed. Disc 1's `12T1_Bently_Exh_HT.xml`
      keeps all 10 loops active at `volume="0.800000"`, whereas ALMS's shadowed copy muted loops
      1–2 (`volume="0.000000"`) and varied volumes `0.65..1.0`. Referenced by `BEN_PMContinental_11`
      (ALMS; Exhaust L3 and EngineIntake L3) and disc 2's `BEN_Continental_04`.
    - `4N1_944_EngAmb_HT.xml` (December IGN `26_pri_65.zip` and Meguiar's `35_pri_65.zip` vs
      September Pennzoil `39_pri_65.zip`; all pri `65`, absent from disc): two `rpm_sample`
      values (`5637/6156` vs `5629/6140`) and DSP curve (overridden by ET `EmissionGroup1` on all
      three cars: `ALF_Spider_86`, `MG_MGA_58`, `AH_Sprite_58`).
    - `4N3_Miata_MG_Int_HT.xml` (Meguiar's `35_pri_65.zip` vs September Pennzoil `39_pri_65.zip`;
      both pri `65`, absent from disc): DSP curves only (overridden by ET `EmissionGroup0` on
      both `MG_MGA_58` and `AH_Sprite_58`; `EngineIntake` is also unused when `EngineAmbient` and
      `Exhaust` are present).
  - Engine `.fsb`: 509 unique / 613 copies (359 disc 1, 68 disc 2, 186 DLC): 62 shared names,
    **0 differing**.
  - Other `.fsb`/`.fev` under `audio/`: 642 unique paths (191 disc 1, 420 disc 2, 31 DLC):
    **0 shared, 0 differing**.
- **Converter rule (`engine_sound._engine_tuning`, `forza_engine`):** order sources as
  `[disc 1, car's own DLC pack, disc 2]` (`145/100 > 65 == 65`), and disc cars never read a pack.
  Disc 1 therefore shadows `_pri_65` pack files as in FM4 (`BEN_PMContinental_11` is the sole car
  of the 676 FM4 cars whose resolved tuning bytes change: its `12T1_Bently_{Exh,Int}_HT.xml` now
  come from disc 1, expanding its Set B `Exhaust` loops from 8 to 10 active recordings `[889, 1088,
  1458, 3033, 3862, 4631, 5132, 6040]`, narrowing `pitch_main` from `0.649..2.198` to
  `0.743..1.538` and `pitch` from `0.302..3.384` to `0.486..2.064`, verified offline in paired
  5-car `out/before` vs `out/after` builds with 0 visual diffs and byte-identical controls
  `BEN_Continental_04`, `AH_Sprite_58`, `ALF_Spider_86`, `POR_959_87`). For equal-priority (`65 ==
  65`) pack-vs-pack collisions (`4N1_944_EngAmb_HT`, `4N3_Miata_MG_Int_HT`), FM4's unstable
  `std::sort` over `XEnumerate` order has no deterministic cross-pack winner, so each car keeps
  its own pack's copy (matching FM4 when that pack is installed alone).

**Built offline** (`engine_sound.forza_engine(..., package=)` and `build_sound` on the 370Z
template, as `engine_sound convert --package` does): 174 of 176 cars get 8+8 loops, and
their banks pass the rebuild's validate, same_structure and lint checks. 173 have
EngineAmbient + Exhaust. BUG_VeyronSS_11 has `NA.xml` for Int and Exh at L0, so it gets
EngineAmbient on both sets. Two misses kept their host's sound in this survey, along with
the disc's Volt and Leaf. See “Electric and hybrid cars” for the later conversion.
- TES_RoadsterS_11 has `NA_*_HT.xml` (bank `NA.fsb`) for every emission;
- HON_CRZ_11 (a hybrid) has `audio_rpm_idle="0"`, like the disc's CHE_Volt_11 and NIS_Leaf_11.

Spot checks against the raw files agree on the ET's idle and redline, the HT's loops
(rpm_sample order, subsong) and the FSB sample counts of the decoded loops. Checked on
MAZ_55_787B_91 (all from its pack), BEN_PMContinental_11 (the pack's Bentley HTs),
ALF_Giulietta_11 (disc banks only), AH_3000_65 (mixed) and POR_959_87.

**Cache.** A bank read from a pack is cached under `out/cache/sound/fm4/dlc/<pack file
name>/`, so no pack's copy can stand in for a disc bank of the same name.

**Format.** FSB4 with XMA, mostly 36 kHz mono; some loops are 48 kHz stereo.
- Every subsong is one whole seamless loop of 0.6–3.4 s, and a sample's pitch is 1 at its `rpm_sample` (HT pitch is always 1).
- Each emission has 10–17 rpm points from idle to past redline.
- No limiter samples and **no off-load set**: Forza applies load only as DSP.
- Turbo, supercharger, gear whine, LFE and backfire come from shared FEV/FSB banks.
- vgmstream decodes XMA to exact header lengths.

**Examples (FH1):**
- The 370Z uses `6N1_350Z` EngAmb, `6N3_350Z` Int and `6N0_VQ35` Exh; FM4 is identical.
- The RX-7 FD uses the genuine 13B `2RT2_RX7` Exh (14 loops) with the RX-8 for EngAmb and a turbo five for Int.
- FM4's RX-7 is all RX-8.

## Electric and hybrid cars (#497)

### FM4 selection and RPM (confirmed-static)

`NA.fsb` disables one harmonic group. In FM4 `default.xex`, the loop reader
at `0x82a7917c` increments r28 at `0x82a7938c` and stores the count at
`4 * (0x175 + group)` at `0x82a793b4..bc`. The comparison against
`"NA.fsb"` (`0x82183374`) at `0x82a793dc..0x82a79410` overwrites that
same count with zero on equality. Even positive placeholder loops in
`NA_*_HT.xml` cannot play. This says nothing about the other groups.

The motor is an independent event. At `0x823d38f4..3920` the dynamics
virtual call at +0x400 returns a config number. The game stores
`config > 5` at +0x10e, reads it at `0x82a85cf0` and passes it to
`0x82a80260`. A zero skips the lookup of `ElectricEngine/ElectricEngine`
at `0x82a80284`. Vtable `0x820080e4` points to getter `0x828158e0`.
Its +0x1b4 field comes from +0x2cb8 (`0x8281e700..704`), in turn from
the config byte at +0x16a (`0x828a6fcc..fd0`).

The database check for stock cars uses `Data_Car.EngineConfigID`.
`List_EngineConfig` gives V, W, I, Rotary, F for 1..5 and E, SH, PH,
SPH for 6..9. As an independent check, joining `List_UpgradeMotor`
on `Ordinal = Data_Car.Id AND IsStock = 1` in the disc + DLC database
gives exactly the six cars above 5. The Leaf and Roadster are 6, the
CR-Z is 8 and the Prius, CT200h and Volt are 9. The conversion reads
the pack's own merge database for DLC cars. This correspondence was
checked across the roster. The database loader's byte assignment was
not traced all the way back to SQL.

- `0x82a7df8c..dff0` reads ET `audio_rpm_idle` and `audio_rpm_redline`
  into +0x3954/+0x3958 with a 32000 upper limit. Zero idle survives.
- The update at `0x822f6404` reaches `0x8235ae7c..aef8`. It normalizes
  physics RPM against +0x394c/+0x3950, maps linearly onto the ET range
  and writes the result to record +0x80. The call at `0x822f6480`
  then copies +0x80/+0x88 into the motor's +0x44/+0x48
  (`0x82353a3c..4c`). `0x82374f20..5c` sets Throttle and ElectricRPM.
- `0x82a7e378..e3c0` reads ET `ElectricMotorVolume` into +0x433c.
  `0x82353b7c..98` multiplies it into the event gain. Even the 370Z has
  this field set to 1, so it cannot identify a motor on its own.

### Recordings and event (confirmed-static, offline-checked)

FM4 disc 1 and FH1 both contain `Media/audio/cars/ElectricMotor/`
with `electricengine.fev` (3191 bytes) and `electricengine.fsb`
(17344 bytes, eight XMA recordings). The FSBs are byte-identical.
The FEVs differ in five bytes. FM4 disc 2 and the 16 packs have
neither file. There is no `NA.fsb` on these media.

In both FEV1 version 0x400000 files, `ElectricRPM` at 0x5dd has an
upper bound of 16000 at 0x5f1. The two runs of four 58-byte instances
start at 0x26f and 0x42d. Each holds a u16 definition index, float
start and width, then at +22 a u32 auto-pitch flag and float pitch
reference. Multiplying the normalized references by 16000 predicts all
eight full `wav/` filenames (3500, 5500, 9500, 12500 RPM in each layer).
Definitions from 0x817 contain the length-prefixed bank name followed by
the FSB index. In pitch order these are 1,2,3,0 and 5,6,7,4. Each FSB
name matches the corresponding FEV name up to the FSB4 truncation.

The three (x, gain, shape) points per layer at 0x37b and 0x52d give
these RPM gains after scaling x. The direct recordings rise from zero
at 0 to 0.291971 at 478.974 and 0.794328 at 2383.456. The wet recordings
remain at zero through 1114.255 (FH1 1114.254) and reach 0.794328 at 2383.456. The
first direct overlap spans 2702.784 to 5690.656. Both Throttle curves
reach unity at full load. These observations explain the zero gain at
rest and supply the fade points without a guessed idle sound.

### Motor level (confirmed-static and offline checks)

FM4 updates the harmonic engine at `0x822f6458` and the motor separately
at `0x822f6480`. ET `GlobalCarVolume` lives at +0x1f60
(`0x82a7e4a8..cc`). The harmonic update evaluates it at
`0x82337080..84`, multiplies the result by +0x3130 and uses that
product in its volume call at `0x82337a40..5c`. Applying this curve to
the motor would zero every recording on the three motor-only sources.

Trace the electric call's f1 backwards instead. At `0x82374ee4..f0`
the event's virtual +0x50 receives f1 unchanged. This is before the
position, Throttle, ElectricRPM, GasolineEngineState and 3dpandist
updates. The caller `0x82353a10` builds the gain as follows.

- `0x82353a50..b14` selects virtual +0x150 or +0x158 by record +0x209
  and multiplies by the listener entry at word index
  `0xee8 + 0x108 * mode + view`. The CMT parser at `0x82a77ce4`,
  `0x82a77e04` and `0x82a7833c..88` fills that entry from
  `Listener/.../OtherVolumes.ElectricMotorVolume`. This field varies
  with the view. The CT200h's Basic Front, Follow and Cockpit entries
  are 0.6, 0.4 and 0.9. The CR-Z omits this attribute in both the
  pack and disc CMT. The listener constructor at `0x82a838b0..c8`
  starts at +0x39b0 with stride 0x420. It initializes the four
  motor entries at +0x1d0 + 0x20 within each listener to 0.8
  (`0x82a76344..68`, `0x82a763d0`, `0x82a763fc`).
- `0x82353b18..54` multiplies by virtual +0x174 and, when record +0x204
  differs from -1, a further +0x24 mix scalar. `0x82353b7c..98` finally
  multiplies by ET `ElectricMotorVolume`. No harmonic curve enters this
  chain. The converter uses the car and recording gains before the
  listener mix. DSF owns the camera and bus offsets for both engines.
  The separate ET `EngineVolume` field at +0x4330 is written at
  `0x82a7e324`. Neither this motor path nor the traced harmonic volume
  call reads it. We do not divide by that value.

The FEV also sets **per-recording gain**. At 0x66b the property count
is six. Six 70-byte records end just before the definition count at
0x813. The float at +16 in each record is a linear gain. Converting
to dB yields exactly -8, -9, 0, -2, -5 and -12 to float precision.
The u32 after each length-prefixed SoundDef name indexes these records.
The subsequent single wave has weight 100 and its own FSB index.
Reading the property by FSB order would assign the wrong gain.

| Recording RPM | 3500 | 5500 | 9500 | 12500 |
|---|---:|---:|---:|---:|
| Direct property | 0 | 1 | 2 | 3 |
| Direct dB | -8 | -9 | 0 | -2 |
| Wet property | 4 | 5 | 2 | 3 |
| Wet dB | -5 | -12 | 0 | -2 |

The master and event fields at 0x161 and 0x1dd, instance +38 and
Throttle endpoints at 0x3cf and 0x581 are unity in both projects.
The converter checks these along with the counts and references.
The RPM gains remain in the layer curves so each is applied once.

The output reference before the layer fade is decoded source RMS
at 32 kHz times ET motor level times definition gain. For a hybrid
this signal shares the exact dB offset already used to transfer its
petrol mix into the DSF bank. That common offset cancels in their
ratio. For a motor-only source the reference is the FEV signal
relative to PCM full scale. There is no petrol track to match, and
DSF 250 supplies no recorded reference. This preserves the authored
signal without using the unrelated donor petrol level.

Use the signed 16-bit range for each motor recording and measure RMS
again after IMA. DSF clamps each voice at 0 dB (`Driver.exe`
`0x00c7594c`). For a hybrid, each recording therefore bounds the shared
offset by `20 log10(decoded RMS / source RMS with authored gains)`.
Take the minimum of the petrol anchor and all these bounds from both
engines. Clamping each voice separately would change their ratios.
Subtract decoded RMS in dB and the Player Exterior parent gain before
quantizing the Sound value to tenths of a dB. The volume RTPCs on
the RPM layers are already neutralized by `retune`. Assign the same
Sound value to all copies so the DSF interior and traffic offsets stay
intact. This specifies the pre-bus conversion. Absolute loudness at the
listener across the two games remains unmeasured.

Across the 122 templates each set's exterior parents span -5..0 dB.
Walking every RPM Sound and its parents found no node-level volume
RTPCs. All volume RTPCs in the associated layers use `vehicle_rpm`.
In the earlier build, template 179 attenuated direct motor recordings
by another 1 dB and the CT200h and CR-Z motor paths missed their
respective +12.65 and +5.34 dB petrol offsets.

To check the mix, rebuild the Volt, CR-Z and CT200h on every eligible
template, then decode the resulting WEMs and add the parent and Sound
gains. Compare each motor voice to its pre-fade target and subtract
each petrol voice's error in the same set to check their relative level.
With separate clamps, 52 of 122 CT200h conversions missed the ratio by
as much as 2.384 dB. The shared limit reduced the offset on those 52 by
0.43..2.39 dB and left the other 70, all CR-Z conversions and the actual
template 179 offsets unchanged. Across all 366 banks, each motor level
was within 0.054 dB and every motor-to-petrol ratio within 0.106 dB
of the pre-listener targets, including voices above redline. These comparisons use
the report's 0.01 dB precision. The Volt's largest error was 0.029 dB.
The interior A path retained its -6 dB offset and all B paths matched
the exterior reference. Every layer volume RTPC was zero.

### FM4 listener balance (#497, confirmed-static)

The harmonic multiplier at `+0x3130` is a distance-ranking gain. The
constructor stores unity (`0x82a83adc`, `0x82a83d80`). The focus branch
(`record+0x209 != 0`, `0x822e723c..7340`) writes rank zero. Other cars
use a distance metric with angular weighting (`0x822e7388..7418`).
`0x82336dc8..6f7c` takes the largest of the four emission limits.
`Media/audio/AudioEngineConfig.xml` sets intake, ambient, exhaust L/R
to 4, 4, 4, 0 and `maxAdditionalCars` to 1. The code uses runtime getters.

At `0x82336f80..7004` a count within the limit leaves the gain alone.
Otherwise the call through `0x82dc370c`, virtual `+0x18` (table
`0x82005d74`, function `0x82376ae0`), returns 1 for rank ≤ 0. For
positive rank it reads `M[i]` at `+0x42cc + 0x24*i` and returns
`sqrt(1 - M[rank]/M[limit])` when `0 < M[rank] <= M[limit]`, else 0.
Within the additional-car range `0x8230b830..b860` limits the change
to `0.75 * dt` per update. Outside it the target is assigned directly.
Thus a normally initialized focus car stays at 1. The product with
GlobalCarVolume at `0x82337080..7090` is a runtime mix term.

The global mixer at `0x82dc3728` uses vtable `0x82007dac`
(`0x828bfd88`). The engine fields are bound at `0x828c1104..116c`
and read from the same XML.

| Virtual | Implementation | Result |
|---|---|---|
| +0x150 | 0x822d4e48 | `[+638] * [+568]` (hex offsets) |
| +0x158 | 0x82342d48 | `[+638] * ([+640] ? [+568] : [+56c])` |
| +0x174 | 0x82370328 | +0x574, gamePlayerEngine = 0.6 |
| +0x178 | 0x822c4f30 | +0x578, gameOpponentEngine = 1.0 |
| +0x2fc | 0x828b7ab8 | Shot record, stride 0x30 |

The Shot parser (`0x828b64e8..6550`) binds +0x20, +0x24, +0x28 and
+0x2c to `engIntakeVolume`, `engAmbientVolume`, `exhaustVolume` and
`opponentVolume`. Shot index −1 at record +0x204 skips the lookup.
Trace the harmonic calls at `0x82337184..7220` and `0x82337cfc..7d78`
against the motor at `0x82353a50..3b98`. Both focus paths use
`+0x150 × +0x174`. The motor shares Shot +0x24 with EngineAmbient.
For opponents the harmonic uses `+0x158 × +0x178` and Shot +0x2c,
the motor `+0x158 × +0x174` and Shot +0x24. The configured engine
factors alone therefore contribute `20 log10(0.6/1.0) = −4.44 dB`
to opponent motor relative to harmonics. The harmonic-only +0x4564
(`0x82337a40..7a5c`) is the shift boost. `0x82a7f5fc..f674` loads
`ShiftVolBoost{Up,Down}{Pct,Time}` for `0x82337098..7180`.
Both percentages are 1.0 in all six ETs below.

The normal harmonic listener read (`0x82337c9c..7cd8`) multiplies the
emission curve by its mode/view entry. The alternate path at
`0x82337c74..7c98` fixes the view to Cockpit (word index 0xed8).
The parser binds EngineAmbient and ExhaustL at +0x3b44 and +0x3b48
(`0x82a77d94..7dd8`, `0x82a78038..80ec`), with mode stride 0x420
and view stride 0x10. Compare the separate motor entry above.
Mode names start at `0x82d8ac7c`, views at `0x82d8ad88`.

Read `Listener/{Basic,Advanced}/{Front,Follow,Cockpit}` in disc 1
`CarModelTuning.zip` and the Limited Collector's Edition CMTs (CR-Z
and Roadster agree with disc). Triples follow that view order.
The last two columns are `20 log10(motor / harmonic)` in dB. The EV
columns compare settings only, since their petrol groups are disabled.

| Mode and car | Motor | EngineAmbient | ExhaustL | vs ambient | vs exhaust |
|---|---|---|---|---|---|
| Basic CT200h, Prius | .6/.4/.9 | .5/.4/.58 | .3/1/.47 | +1.58/0/+3.82 | +6.02/−7.96/+5.64 |
| Basic CR-Z | .8/.8/.8 | .8/.8/.8 | .8/.8/.8 | 0/0/0 | 0/0/0 |
| Basic Volt | .5/.5/.8 | .8/.8/.8 | .8/.8/.8 | −4.08/−4.08/0 | −4.08/−4.08/0 |
| Basic Leaf | .6/.6/1 | .8/.8/.8 | .8/.8/.8 | −2.50/−2.50/+1.94 | −2.50/−2.50/+1.94 |
| Basic Roadster | .7/.7/1 | .8/.8/.8 | .8/.8/.8 | −1.16/−1.16/+1.94 | −1.16/−1.16/+1.94 |
| Advanced CT200h, Prius, CR-Z, Volt | .8/.8/.8 | .85/.8/.85 | .85/.8/.85 | −.53/0/−.53 | −.53/0/−.53 |
| Advanced Leaf, Roadster | .8/.8/.8 | .8/.8/.8 | .8/.8/.8 | 0/0/0 | 0/0/0 |

In Basic Follow the CT200h and CR-Z have the same motor/ambient
ratio despite their different motor gains. Their motor/exhaust ratios
differ by 7.96 dB. No single bank offset preserves all views. The
converter keeps the common pre-listener reference. The motor-only
path uses a 0 dB reference while hybrids inherit the petrol offset.
Listener balance still needs unmuted captures at matched RPM, load
and camera. The combined sweep RMS below includes petrol on hybrids.

### Conversion to DSF

The converter requires the original ET, a positive motor level, and either
three explicitly disabled HT groups or three usable groups whose first
audible loops all start above idle. FM4 also requires the config check.
FH1 also checks the dynamics config against 5. The virtual +0x44c
result becomes `config > 5` at +0x113 (`0x824d690c..693c`).
`0x82bd2f2c..30` passes this byte to `0x82bcb4e8` where zero skips
the event lookup at `0x82bcb50c`. This gate predicts that FH1 skips
the motor event for its traffic Leaf (config 3). FM4 enables the event
for the same NIS_Leaf_11 (config 6). For FH1 ports we require the
FM4 motor-only tuning shared by the
Volt, Leaf and Roadster.
All three groups must be explicitly disabled, with zero cylinders,
0..13999 audio RPM, motor level 0.35 and all ten `GlobalCarVolume`
coefficients and knots zero. The FH1 and FM4 Leaf ETs differ only in
`ShiftVolumeScalar` and a comment, and the motor FSBs are identical.
The port deliberately uses FM4's selection with the matching FH1 media.
The FH1 prediction has no in-game audio capture. The FH1 Prius has a usable traffic
exhaust and two disabled groups, so it keeps its existing conversion.

Both files must resolve through the supplied `forza_audio.Source` objects
on every conversion. The bank contents key the decoded WAV cache and use
the same decoder as petrol banks. A pack alone fails with `no FM4 disc
images`. With only disc 2 the Tesla lacks the NA HT files and the CR-Z
lacks complete emissions. A partial CR-Z cannot pass the zero-idle check.

| Production source | Audio RPM | Motor level | First active ExhaustL min (sample) | First active EngineAmbient min (sample) |
|---|---:|---:|---:|---:|
| FM4 Volt, FH1 Leaf, FM4 DLC Roadster | 0..13999 | 0.35 | disabled | disabled |
| FM4 DLC CR-Z | 0..5800 | 0.30 | 810 (930) | 1127 (1370) |
| FM4 CT200h | 869..5515 | 0.25 | 3433 (3876) | 4016 (4433) |

The CR-Z uses `4N3_B16a_CRZ_Exh_HT.xml` and `4N0_B20a_CRZ_EngAmb_HT.xml`.
The CT200h uses the Prius pair in “Muted HT loops”. Its intake begins at
1280 and stays outside the two selected petrol sets. Both hybrids keep
their petrol recordings. With a motor covering the low range the converter
can respect both HT lower bounds, including traffic's B-only path.

DSF has its own Volt (250). Its v48 bank contains no embedded media.
Set A uses twelve plugin voices (0x640002), B is absent and +94/+98
are zero. The port uses DSF's sample playback path to carry the Forza
recordings. Like 250, motor-only ports clear throttle and backfire
event references. They replace every template RPM voice and remove its
media. The template's gear events and shared HUD tone switch remain.
Both `FUN_00552920` and state-3 `FUN_00554230` reject zero at +94
(`+94 != 0` and `+98 != 0`, see “VSVH”): writing `0` disables DSF's
`(p40..p42) -> (VSVH+94..+98)` mapping and sends raw physics RPM
directly to Wwise `vehicle_rpm` (capping `CHE_Volt_11` near its physics
redline instead of 13999 RPM and breaking `NIS_Leaf_11`,
`TES_RoadsterS_11`, and `HON_CRZ_11`). `build_sound` therefore allows
`idle == 0` in the Forza ET only with the separate motor, writes
`VSVH+94 = max(1, round(idle))` (`1` for zero-idle motor banks, keeping
`0 < VSVH+94 < 5000` active in both paths), and starts direct-layer
voice 0's crossfade at `(1.0, 0.0, 4)` so standstill `vehicle_rpm = 1`
evaluates to exact `0.0` gain. The archive lint requires
`0 < VSVH+94 < 5000` on every `dsfforza` bank (rejecting `VSVH+94 == 0`
even when motor layers are present). A structure comparison checks the
original template against the retuned bank before adding motor children.
A second comparison checks the expanded bank across the final ID remap.

Each RPM layer gets four motor voices sharing the same four recordings
per set. B carries the direct recordings so AI can hear them. A adds
the wet layer. Use linear gain points and DSF's sine in / reciprocal
out over the event's overlaps. Pitch uses the existing logarithmic rule
and ±4800 cent bound with shared knots across overlapping motor and
petrol voices, including the serialized float32 fade boundaries. Motor
pitch holds at the event's 16000 RPM limit. These are DSF routing and
interpolation choices. The templates supply camera, bus and load behavior.
We use the full-load source gains and do not emulate FMOD throttle DSP.

### Checks and limits (offline, 2026-12-20)

Of 721 production source choices, 710 ordinary ETs and six substitutes
stay outside the motor path. The five above include all four former
fallbacks, projecting 717 to 721 Forza banks. Seven cars rebuilt,
including the 370Z and RX-7 controls. Their SBAK, VSVH and sweep WAV
were byte-identical to master. Separate FM4 Leaf and Prius conversions
also selected the expected event. On all 122 eligible vanilla templates
the Volt conversion left exactly eight motor media under the play events.

All five banks parsed with wwiser. vgmstream agreed sample-for-sample
with the WEM decoder on 40/40 motor recordings. SNR against the decoded
XMA resampled to 32 kHz and normalized to the encoder's input peak was
40.95..51.85 dB. Largest absolute last-to-first sample step was 0.126
full scale. In the offline sweep WAVs, RMS during the idle (0..1 s)
and redline (7..8 s) holds was 0 and 0.10940 for the motor-only cars,
0 and 0.27020 for the CR-Z, 0.03365 and 0.21934 for the CT200h. These
figures include the sweep renderer's 0.9 peak limit. Every B layer covered each
integer RPM from max(1, idle) to redline. The six hybrid layer onsets
matched the table. Overlap detune was 0.0 cents and pitch error at most
27.9 cents within the event on these five production banks. Across the
122 templates using the default RPM span, the largest overlap detune
was 1.0 cent on the CR-Z and 0.2 on the CT200h.
Against unbounded pitch the three motor-only
reports show 272.7..312.9 cents at theoretical overrun (18721..19162 RPM)
because the event ends at 16000.

These checks do not measure in-game audibility, the final load mix,
loop seams or voice limits. Verify launch, hybrid handoffs and overrun
in an unmuted game (#497).

## Pitch and crossfades (#461)

Ports sounded too low (the F50 GT, the LFA in v0.1.8) or off in the blend between loops.
There were two causes, both from the data.

**1. p596 (confirmed-static).** The bank gets rpm + p596·(rpm²/p42 − rpm) (above). The quadratic
leaves idle and the redline where they are and lowers everything between. With p596 = 0.5 the
middle of the range plays 0.75× (−5 semitones). Near idle the shaped rpm falls below p40,
and the floor at VSVH+94 holds the sound at the bank's idle up to about 2× idle.
- Vanilla: 0.5 on 75 cars (the exe default), 0 on 42, 0.25 on 27, 0.15 on 3, 0.75 on 2, 1.0 on
  1. Cars that share a bank (same media) have different p596 (0 and 1.0 on the bank of
  126/129/184). So p596 is Reflections' per-car tuning of how a vanilla bank follows that car's
  engine, not a property of the recordings.
- Ports copied the host's VO3D: p596 0.5 on 309 of the 717 Forza-sound cars of the v0.2.1 build,
  0.25 on 226, 0.75 or 1.0 on 16, 0 on 163.
- Forza's loops play at audio rpm / `rpm_sample`. The HT gives each loop the rpm at which its pitch
  is 1, and the HT pitch is always 1, so the pitch is linear in the rpm. With p596 = 0 the shaping is
  the identity, so a port's bank gets an rpm linear in its engine rpm:
  VSVH+94..+98 over p40..p42, and the ET's audio idle at idle and its audio redline at the redline.
- **Rule:** with the Forza bank, `port_car.fit_forza_sound` sets p596 = 0. A car that keeps its
  host's sound keeps the host's p596. Measured on the v0.2.1 roster (`vehicle_rpm` with the
  host's p596 against p596 0, idle..redline): 554 cars were 100 cents or more low somewhere,
  median 376, p95 875, worst 1980 (p596 1.0). The F50 GT (p596 0.5 from host 232) got 4917 rpm
  where 6400 was due at mid range; the LFA (host 182) had p596 0 in v0.2.1.

**2. Pitch curves of loops heard together (confirmed-static, offline-checked).**
- Vanilla: across the 122 template banks (1986 loop curves), every pitch curve is
  1200·log2(x/R) sampled on its set's one x grid and ends at x = 12000. Every crossfade peaks at its
  loop's R (1962 of 1986; the rest within 2%), and VSVH+94/+98 are the first and last R on most sets
  (201 and 160 of 254). Joined linearly, a curve is off 1200·log2(x/R) by an amount that depends only
  on the two x around it, not on R. So the two loops of a crossfade are off by the same amount and
  stay in tune with each other: on all 122 banks the largest difference between two loops heard
  at once is ≤ 1 cent (`engine_sound.pitch_error`, "detune"). The absolute error is a median 35 cents.
- Ports before: each loop's curve kept the template's x with the one point nearest its Forza R
  moved onto R. Neighbours then had different x, so in every crossfade they were out of tune
  with each other: detune median 53 cents, all 717 cars at least 28, max 112. That makes the
  chorus or phasing a player heard in the blend. The crossfades were warped from the 0-cent
  crossings (921, ...) instead of R (902, ...), so they peaked 1–2% off the Forza R.
- **Rule** (`engine_sound.retune`, `shared_grid`):
  - The crossfades are warped from the template loops' R (`recording_rpm`: each point gives
    R = x/2^(cents/1200); all of a vanilla curve's agree to 0.3%) to the Forza R, so they peak there.
  - Each layer's loop curves are built on shared x points over the `vehicle_rpm` range the game
    sends (`vehicle_rpm_span`: VSVH+94·0.99 up to the value at p42·(1 + p364)·1.1, times 1.01).
    The knots are the span's ends and the crossfade ends (the loops' R); more points go into the
    largest log steps while every loop heard there has one to spare. Leftover points sit below
    the range where the loop is heard. Each curve keeps its template's point count and ends at
    max(12000, the span's top). Before, a car whose span passes 12000 (35 cars) had its pitch
    held there: the F50 GT, 12000 at the redline, revs to about 16000.
  - Roster (v0.2.1's templates and loops, curves rebuilt; `pitch_error` over each car's span):
    detune median 53 → 0 cents (max 112 → 0), largest pitch error median 60 → 5.5 cents
    (max 636 → 12.6). In 4 cars (AUD_2_R8_06, SUZ_1_SX4_11, AUD_3_R18TDI_11,
    FOR_TransitSSV_11) a loop recorded below the car's idle is never heard; it keeps the template
    x with one point on R.

**VSVH+94/+98 = the ET's `audio_rpm_idle`/`audio_rpm_redline` (confirmed-static, #548).** Decoded
from `FH1 default.xex`:
- `0x824d6600..0x824d6630` loads `StallRPM` and `RedlineRPM` into `+0x48`/`+0x4c` of the car audio
  info struct; `0x82bccaf0..0x82bccafc` copies those physics fields into `+0x39bc` (physics idle)
  and `+0x39c0` (physics redline).
- `0x82bc8df0..0x82bc8e58` parses `<EngineSettings>` `audio_rpm_idle` (`+0x39c4`) and
  `audio_rpm_redline` (`+0x39c8`), capping each at `0x7d00` (`32000`).
- `0x82bbff3c..0x82bbffb8` maps physics rpm onto audio rpm linearly every tick (with no idle
  clamp in this block):
  `rpm_norm = (physics_rpm - phys_idle) / (phys_redline - phys_idle)`,
  `audio_rpm = audio_rpm_idle + rpm_norm * (audio_rpm_redline - audio_rpm_idle)`.
This is the exact same linear mapping DSF's `FUN_00552920` performs from `p40..p42` onto
`VSVH+94..+98` when `p596 = 0`, confirming that setting `VSVH+94/+98` to `audio_rpm_idle` /
`audio_rpm_redline` reproduces Forza's exact pitch trajectory from idle to redline.

**In game (confirmed-runtime).** `dsfcars.asi` with `[soundlog] log=1` (`mod_soundlog.cpp`)
logs, per engine sound, the engine rpm, the shaped rpm, the `vehicle_rpm` sent, VSVH+94/+98,
p40, p42 and p596. Setup: headless VM 1, `run-series.ps1 -Vm -Dyno -DynoKeys 'Up:25,Down:6'`.
"Before" is a master build (7fe208d) of the same three cars and "after" this branch,
`out/b461/{before,after}`. Runs vm1-20261105-122059 and -122358 (IDs 1, 2), -122756 and
-123124 (ID 3, vanilla 227). Each line below is the median of the logged updates near that
engine rpm, with "linear" the value p596 = 0 gives:

| Car (p596 before) | engine rpm | sent before | sent after | linear |
| --- | --- | --- | --- | --- |
| LFA (0, host 182) | idle 614 / redline 8633 | 800 / 8823 | 800 / 8889 | 800 / 8795 |
| F50 GT (0.5, host 232) | mid ~6000 | 5312 at 6203 | 6318 at 5772 | 6809 / 6343 |
| 2002 Turbo (1.0, host 126) | mid ~3500 | 2256 at 3528 | 4069 at 3612 | 4104 / 4199 |
| vanilla 227 (0) | idle 632 / mid 4260 | 902 / 3600 | | 902 / 3611 |

- The sent value equals max(VSVH+94, VSVH+94 + n·range) of the logged shaped rpm on every line
  (ratio 1.0000, 0.9999..1.0001). The jitter didn't act: rec+0xB0 stayed 1.
- Shaped rpm over the p596 shaping of the engine rpm: 0.94..1.04, the 0.1 noise at about half
  its bound.
- The F50 GT was 430 cents low at mid range before and the 2002 Turbo 1036 cents; after, both
  are within the noise of the linear value, as vanilla 227 is.
- This checks the rpm the bank gets, not what Wwise plays: the VMs' audio is muted, and nobody
  has listened.

## Muted HT loops (Part of #571)

Some ports dropped silent at idle (`DOD_ChargerSRT8_06`) or high rpm (`POR_CarreraGT_03`).

**Cause (confirmed-static, offline-checked).** Because Forza shares one `.fsb` recording
across many cars, its sound designers disable unwanted subsongs per car in the car's
`_HT.xml` by setting `volume="0.000000"` on those `<Loop>` entries and widening the adjacent
active loops' `rpm_min`..`rpm_max` to bridge the gap:
- `POR_CarreraGT_03` (`10N2_CGT_292_{EngAmb,Exh}_HT.xml`): loop 14 (`8340 rpm`) has
  `volume="0.000000"` in both emissions, while loop 13 (`7577 rpm`, volume 1.0/0.8) extends
  up to `rpm_max` 18584 / 13384. Loops 1, 2, 11 (EngAmb) and 9, 11 (Exh) are muted the same
  way.
- `DOD_ChargerSRT8_06` (`8N1_SRT8_EngAmb_HT.xml`): loop 0 (`729 rpm`) has
  `volume="0.000000"`, while loop 1 (`1080 rpm`, volume 0.3) starts at `rpm_min="806"`.
- `BUS_TOUR_12` / `KEN_T440_12` (`Traffic_8D1_Duramax_EngAmb_HT.xml`): 3 loops total; loop 1
  (`1508 rpm`) has `volume="0.000000"`, while loop 0 (`735 rpm`) runs to `rpm_max="3000"` and
  loop 2 (`1978 rpm`) starts at `rpm_min="546"`.

Across all 721 cars (FH1, FM4 disc 1+2, 16 FM4 DLC packs), `<Loop volume>` takes 1,001 exact
`0.0` entries, 0 negative entries, and 21 small positive entries (`0.01..0.04`, intentionally
quiet idle loops whose neighbours are not widened). No emission on any car has all loops
`volume <= 0`.

Before this fix, `forza_engine` and `pick_loops` kept `volume <= 0` loops, and `build_sound`
multiplied their PCM by `0.0` and encoded all-zero silence into the bank:
- On the 717 Forza-sound cars, 279 cars (315 sets, 501 slots) had at least one zero-volume
  slot, and 22 cars had both Set A and Set B silent on the exact same slot (`POR_CarreraGT_03`
  [7], `AUD_R8GT_11` [0, 1], `FER_599_06` [0, 1], `FOR_GT_05` [1, 2], `MCL_59_MP412C_11`
  [1, 2], `TVR_Sagaris_05` [0, 1], `BUS_TOUR_12` [5, 6], `KEN_T440_12` [5], `LEX_CT200h_11`
  [0..4], etc.).

**Rule** (`engine_sound.forza_engine`, `engine_sound.pick_loops`):
- `forza_engine` skips HT loops with `volume <= 0` before reading their WAVs; if every loop in
  an emission is muted, that emission is recorded in `missing` so `pick_emissions` falls back
  to another audible emission (or to the host bank if none is audible).
- `pick_loops` also filters `volume > 0` first (falling back to all inputs only if every loop
  passed directly to it is muted), before applying the `redline * 1.1` cap or synthetic gap
  splitting.

**Roster effect (offline-checked, 717 Forza-sound cars):**
- Zero-volume slots: 279 cars (501 slots; 22 cars simultaneously silent on both sets) → 0 cars
  (0 slots).
- Cars changed: 279 (315 sets); emission choice changed on 0 cars; 17 sets newly use
  `pick_loops`'s synthetic split of active loops (e.g. `BUS_TOUR_12`/`KEN_T440_12` splitting
  their 2 active loops `[735, 1978]` instead of duplicating muted loop `1508`).
- `pitch_error` over each car's span: median 5.5 → 5.4 cents (p95 9.2, max 12.6 unchanged);
  `detune` stays 0.0 cents on all 717 cars.
- `pitch_main`: median 0.788..1.257 → 0.772..1.247; extremes widen from 0.313..2.382 to
  0.196..3.052 (`pitch`: 0.311..3.279 → 0.196..5.086). The high extreme (`3.052` on the
  Vipers using `10N2_SRT10_EngAmb`, whose active loops jump `529 → 2721 rpm` across muted
  loops 1 and 2) was previously hidden because a zero-PCM slot sat between them.
- **Hybrid note (`LEX_CT200h_11`, see #497):** uses FM4's Prius HT files
  (`4N0_AusMini_Prius_EngAmb_HT.xml`, `4N2_SVTF_Prius_Exh_HT.xml`), which mute loops 0..8
  in EngineAmbient and 0..7 in ExhaustL. Filtering
  `volume <= 0` leaves 4 usable active EngAmb loops (`4433..6011`) and 5 Exh loops
  (`3876..6024`) within the selection range. The earlier conversion pitched the first
  ones down to `0.196×`/`0.224×` at idle (`869 rpm`). The separate motor now covers idle.

## Volume mixing (#571)

Ports varied widely in loudness against vanilla cars, sounded too quiet on most cars, lost
their engine-vs-exhaust balance, and dropped too quiet at idle (`DOD_ChargerSRT8_06`,
`NIS_370Z_10`). There were four systemic causes, all decoded statically from `Driver.exe`,
`WWiseDefault.pck`, and Forza (`FH1 default.xex`):

1. **Whole-set peak-crushing:** scaling an entire set's PCM by one scalar and capping the
   set's loudest single sample at `0.97` crushed 782 of 1,434 sets (54.5%; 548 of 717 cars)
   by more than 1 dB whenever one loop had a higher crest factor.
2. **Template `Sound.volume` + `Layer` `vehicle_rpm` `param=0` RTPC double-attenuation:**
   vanilla templates already attenuate their own idle loops via negative `Sound.volume`
   (down to `-20 dB`, e.g. `-12 dB` on Tanner 62, `-17 dB` on 135) and `Layer` `vehicle_rpm`
   `param=0` RTPCs (e.g. `-3 dB` to `+6 dB`). Keeping those curves on top of Forza's already
   attenuated idle loops double-attenuated idle by 6–15+ dB and skewed the RPM contour.
3. **Ignoring Forza's DSP and global volume curves:** Forza modulates each emission by
   `<HarmonicTunings><EmissionGroup0..3><Volume><Gain>` (overriding HT `<DSP><Volume><Gain>`)
   and `<GlobalCarVolume>`, and idles at `throttle = 0`, whereas DSF's `FUN_00552920` forces
   `vehicle_engineload = 1.0` below `1.1 * p40`.
4. **Independent per-set RMS matching:** normalizing Set A and Set B separately to each
   template set's max loop RMS erased Forza's own engine-vs-exhaust (`A - B`) balance and
   ignored template ancestor volume offsets (`-5..0 dB`).

### DSF / Wwise v48 mixer maths (confirmed-static)

Decoded from `Driver.exe` (PC 1.04) and `WWiseDefault.pck`:

- **`AkCurveScaling_dB_96_3` (`scaling=2`):** `Driver.exe 0x00c85800` (table init
  `0x00c67700`, called from `CAkConversionTable::Convert` `0x00c65970`). Stored `y` in
  `[-96.3, +96.3]` maps to `0` for `y == 0`, `±96.3` at/beyond `±96.3`,
  `20 * log10((96.3 + y) / 96.3)` for `y < 0`, and `-20 * log10((96.3 - y) / 96.3)` for
  `y > 0`. Inverse: `y = sign(dB) * 96.3 * (1 - 10^(-|dB| / 20))`. Implemented in
  `wwise_bank.db963_to_db` / `db_to_db963`.
- **`AkCurveScaling_db_255` (`scaling=1`, Layer crossfades):** `Driver.exe 0x00c857b0`:
  `dB255(y) = (20 * log10(y / 255) + 96.3) * (255 / 96.3)` for positive table
  indices, with zero mapped to zero. See the voice calculation below.
- **`Sound.volume` (`init[0]`):** loaded as signed `int16` in tenths of dB
  (`round(vol * 10)`, `0x00c7b6b0 -> 0x00c7aa30`), read back as `movsx * 0.1` (`0x00c87f45`),
  with **no clamping on load**.
- **Additive hierarchy sum:** `CAkParameterNode::GetAudioParameters` (`0x00c87e20..0x00c8824d`)
  and `CAkLayer::GetAudioParameters` (`0x00c8bb10..0x00c8bb64`) sum
  `V_raw = V_Sound + V_Layer + V_ancestors + RTPC_Layer_param0(rpm)`.
- **Hard `0.0 dB` voice volume ceiling:** `CAkPBI::CalculateMutedEffectiveVolume`
  (`0x00c758d0..0x00c759a4`, specifically `0x00c7594c..0x00c75954`) clamps
  `fVol = min(0.0f, V_raw + VolumeOffset)`. Positive `Sound.volume` (`+0.1..+5.0 dB`)
  therefore cancels negative ancestor volumes (`Switch.volume + Layer.volume`, `-5..0 dB`)
  cleanly up to `0.0 dB` effective voice gain and never relies on gain `> 0 dB`.
- **Bus routing (`WWiseDefault.pck`, offline-checked across all 122 templates):** identical
  on all 122/122 templates:
  - Player Exterior: Set A `0x043e8270` (`0 dB`), Set B `0x3168b708` (`0 dB`) → parent
    `0x064f0542` (`-3 dB`).
  - Player Interior: Set A `0x09f029f5` (`0 dB`), Set B `0x2936bbea` (`0 dB`) → parent
    `0x04818fe6` (`-3 dB`). Ancestor volume offset vs Exterior is strictly `-6.0 dB` on Set A
    (957/957 slots) and `0.0 dB` on Set B (956/956 slots).
  - AI: `0x25694f2e` (`0 dB`) → parent `0x3328b8f2` (`-4 dB`), with `0.0 dB` ancestor offset
    vs Set B Exterior (488/488 slots). Setting `Sound.volume` identically on all `Sound`
    objects of a slot therefore preserves exact vanilla Interior and AI offsets on every
    template.
- **FX (`0x690003`, `AKPLUGINID_PARAMETRICEQ`):** `vehicle_engineload` RTPCs `param=1, 6, 11`
  (`scaling=2`, `-90.22 -> 0.0` = `-24 -> 0 dB`) drive Parametric EQ Bands 1, 2 and 3 Gain;
  `OutputLevel` (payload +51, runtime +0x40) is `0.0 dB` on 732/732 instances.

### Wwise RTPC interpolation (#571, #497, confirmed-static)

In PC 1.04, `Driver.exe` at `0x00c65970..65a78` scans 12-byte
`(float x, float y, u32 interp)` points. Outside the range it holds
the endpoint. Exact matches return the first matching knot's y.
Between knots, use the **lower** knot's type and the single-precision
fraction `t = (x - x0)/(x1 - x0)`. Type 4 does the full linear blend
with SSE scalar floats at `0x00c659f2..65a19`. Type 9 holds y0 up
to the next knot (`0x00c65a1f..65a29`). The call at `0x00c65a5e`
dispatches through `0x00c678b0` and the nine entries at `0x00c67b04`.
The other curves finish `y0 + weight * (y1 - y0)` on the x87 stack
and store a float.

`0x00c54917..492b` passes 333 twice and mask 0xff.
`0x00c674d0..75c4` binds three functions over [0, 1].
`0x00c85600` computes the step in double precision and stores each
result as float. At `u = i/332`, i = 0..332, the samples are

- P at +8, `u^1.41` (`0x00c85740`, double at `0x00ea7020`,
  power routine `0x00c2cf30`).
- R at +0xc, `1 - sin((1-u) * 1.5707963705062866)`
  (`0x00c85750`, double at `0x00de3010`, the float32 value of π/2).
- C at +0x10, `u³` (`0x00c85930`, integer exponent 3).

Below, P, R and C mean table lookups. `0x00c856e0` truncates the
scaled index `332*u` and blends adjacent floats by its fractional
part. Reflected arguments round to float before the lookup.

| ID | Name | Weight | Dispatch address |
|---|---|---|---|
| 0 | Log3 | 1 − C(1−t) | 0x00c679bf |
| 1 | Sine | 1 − R(1−t) | 0x00c6798b |
| 2 | Log1 | 1 − P(1−t) | 0x00c67957 |
| 3 | InvSCurve | (1−R(1−2t))/2 below ½, (1+R(2t−1))/2 otherwise | 0x00c67a7a |
| 4 | Linear | t | 0x00c678c9 |
| 5 | SCurve | R(2t)/2 below ½, 1−R(2−2t)/2 otherwise | 0x00c679f3 |
| 6 | Exp1 | P(t) | 0x00c678eb |
| 7 | SineRecip | R(t) | 0x00c6790f |
| 8 | Exp3 | C(t) | 0x00c67933 |
| 9 | Constant | 0 in the open interval | 0x00c65a24, before dispatch |

Scaling follows interpolation. The scaling 2 table has 333 entries
over the float endpoints ±96.3 (`0x00c676e7..771e`, `0x00c85800`).
`0x00c65a8c` calls the clamped lookup at `0x00c858d0`.
Layer associations pass **scaling 1** at `0x00c8be79..be84`,
stored at table +8 by `0x00c6823f..824a`. The initial and live
reads at `0x00c8bc28` and `0x00c8b6a5` go through the same evaluator.
`0x00c65a9e` interpolates a **256-entry** table
(`0x00c67693..76ba`, `0x00c857b0`) sampled at integers 0..255.

For a single layer fade, let m be that scaled value times the float
reciprocal of 255 (`0x00dea50c`). `0x00c758f0..75994` multiplies
mute ratios, caps the voice at 0 dB (`0x00c7594c..75954`), then
stores `(min(0, voiceDB) + 96.3) * m - 96.3` in single precision.
A rising Sine 0→255 gives 180.31224 at halfway. After scaling this
gives −3.01032 dB on a capped voice and −8.82276 dB on a −6 dB voice.
Thus multiplying PCM by the raw fraction alone misses an interaction
with voice level. The preview still treats a zero fade as silent and
uses ideal dB-to-amplitude conversion. It does not simulate the final
bus, spatial processing or the game's control update cadence.

**Offline checks.** The 150 vanilla vehicle banks contain point IDs
0, 1, 2, 4, 5, 6, 7, 8 and 9 across node RTPCs, layer RTPCs and
associations. ID 3 has a dispatch entry but no observed point.
All 122 eligible templates have both 1 and 7 in Player Exterior RPM
fades. `curve_at_many` now evaluates the stored types. The sweep uses
each distinct float RPM and passes exact indices to the mixer. The
converter retains its existing linear coordinate maps and template
RMS reference, including the analytic scaling 2 conversion.

Emulating the 1.04 x86 functions with a stand-in allocator reproduced
all 1,588 table floats and all 26,580 rising/falling probes (1,329
per direction per ID). On vanilla 182, 176, 250 and 179 and rebuilt
FM4 Carrera GT, Charger SRT8 and CR-Z banks, compare each distinct
curve at its knots, three interior fractions and both outer clamps.
All 11,247 raw, 1,330 scaling 1 and 1,486 scaling 2 probes agreed at
float precision. Replacing the interpolator, volume lookup and voice
dB calculation by emulated calls also gave identical 30-sample sweep
probes on all seven banks. Volt 250 has no embedded loops and gives
silence. The CR-Z uses donor 179. These checks cover the offline
calculation only, without a live game recording.

### Original HT handoffs (#571, confirmed-static)

FM4 `0x823395f0..3971c` and FH1 `0x82bc4ed8..5004` use the same
0x20-byte records, with volume at +4, minimum at +8 and maximum at
+0x10. The previous maximum at −0x10 and next minimum at +0x28 come
from the **original neighbors**, even if their volumes are zero.
The first record uses 0 for the previous maximum and the last uses
32000 for the next minimum. For a multi-loop group the branches are

1. Outside [minimum, maximum], the recording is inactive.
2. Below the previous maximum, use `t = (rpm - minimum)/(previous_max - minimum)`.
3. Otherwise, above the next minimum, use `t = (maximum - rpm)/(maximum - next_min)`.
4. Otherwise the weight is 1.

Both fades use `3.3219292163848877 * log10(1 + t)`. The float
multipliers are at FM4 `0x82000de4` and FH1 `0x8213b144`.
The calls at `0x823396e4` and `0x82bc4fcc` go to `0x822f8990`
and `0x82a80d08`, which multiply the natural log by the double
0.4342944819032518 (`0x82079540` and `0x820d8110`). The callers
round to single precision before multiplying by the fade constant,
then apply loop volume and emission gain. Halfway gives 0.584963.
This describes the source data. The DSF banks still use DSF curves.

- The Porsche Expansion Pack's `10N2_CGT_292_{EngAmb,Exh}_HT.xml`
  mutes index 14 (8340 RPM). #651 already excludes it. Both final
  recordings on donor 182 are index 13 (7577 RPM). At the ET redline
  of 8550 the source still uses the muted neighbor's minima 7234 and
  7534 against maxima 18584 and 13384, predicting 0.914 and 0.869.
  The converted curves hold 255 there. This predicts no terminal gap.
- In `8N1_SRT8_EngAmb_HT.xml` the muted 729 RPM recording ends at
  900. The first active loop starts at 806, so FM4 gives 0.749 at
  the Charger's 870 RPM idle. The L3 `8N3_PanozGTLM_Exh_HT.xml`
  starts with (min, recording, max, volume) of (500, 1915, 2438, .50)
  and (2188, 2710, 3120, .80). The source handoff is 2188–2438 RPM.
  Before the general handoff rule, donor 176 B0 spanned 1915.06–2710.04
  RPM. The idle-only rule did not apply because 2438 exceeds 1915.

**Headroom (offline).** In the cached 721-car `dngvehicles.json`,
718 cars have 11,346 petrol slots in `forza_sound.sets.*.loops`.
Subtract `wav_rms_db` from `target_eff_db` per petrol slot, using
the report's hundredths of a dB. The excess above the 0 dB ceiling
exceeds 1 dB on 364 slots across 138 cars. The largest is 6.94 dB
on `FER_360_99`. Subtracting `effective_db` instead gives the same
counts. See “Headroom and EQ safety” for the full-precision audit
and “Dynamic full-load RPM gain” for the replacement of static samples.

### Retained HT handoff intervals (#571, confirmed-static, offline-checked)

**Selection.** Replay `pick_loops` from the original FM4 and FH1 HT groups
using each production car's game, DLC source, selected emissions, redline
and template widths. Compare the recording RPMs with the 721 cached
`dngvehicles.json` reports. All 11,346 petrol slots agree. The 170 FH1
and 551 FM4 cars include 715 petrol cars, three hybrids and three electric
cars. That gives 1,436 petrol sets (711 EngineAmbient, 725 Exhaust).
A pair here means two consecutive **selected slots** within one set.

| Original records between the two slots | Pairs |
| --- | ---: |
| None, consecutive in the same HT group | 4,469 |
| Active only | 5,167 |
| Muted only | 82 |
| Both active and muted | 14 |
| At least one synthetic split slot | 178 |
| Total | 9,910 |

Original order is assigned before filtering, as required by the offsets
in "Original HT handoffs". A synthetic slot has no order. All 4,469
consecutive pairs have increasing recording RPM and a positive overlap.
Six have out-of-order bounds. In the first three A records of
MER_CLK55AMG_03, MER_SLK55AMG_10 and MER_SLK55AMG_12 the maxima start
2243, 2107 and the minima end 1929, 1825. Neither nominal transition
lies entirely within both active intervals. Keep both warped fades.
Of the 4,469 pairs, 300 start before the lower recording RPM and 233
finish above the higher one. Recording RPM is a pitch reference.

**Layer rule.** The 4,308 petrol layers all have three points per
association. Each outgoing segment and its partner's incoming segment
have identical x endpoints, including the wider AI transitions. Across
the 4,469 consecutive pairs and their layers, both partners occur 11,581
times, only one 1,486 times and neither 340 times. Move the two segments
together only where both are present. Preserve the vanilla interpolation
types. For an interior recording the four x coordinates are the start
and end of its incoming transition followed by the start and end of
its outgoing transition. Hold 255 between them (Constant, ID 9).
Coincident middle points share one peak. A flat first or last segment
needs no extra point. A slot-0 cutoff is a real incoming fade and stays
fixed, as does any handoff across a missing, muted or synthetic slot.

For each ordered pair start with [next minimum, previous maximum].
The source's incoming branch takes precedence over the outgoing one.
In 39 selected consecutive triples the third minimum precedes the
first maximum. For example, AUD_RS6_03 B1 is still fading in at 1102,
so B0/B1 runs 866–1116 and B1/B2 runs 1116–1352. Delay both sides of
the second transition until the first finishes. Where the neighbouring
transition is fixed, intersect with the remaining space. If no positive
interval remains, restore that template handoff and recheck its neighbours.
This preserves DSF's two-voice transitions. It cannot reproduce three
simultaneously active Forza recordings. With original neighbours counted
even when omitted, 76 pairs cross an earlier maximum at their start
and 85 cross a later minimum at their end.

**Roster comparison.** Local `out/ht` run against b502edf8. Read the
production VO3D (40, 42, 364), VSVH and SBAK from each cached car chunk.
Retune the corresponding vanilla template, transfer its pitch and layer
points to the existing bank, rebuild and reparse. For hybrids run the
whole sound builder because adding the motor resizes the pitch grids.
Rebuild the four zero-idle baselines too, since the cache predates
the 1 RPM VSVH floor. All three electric-only banks are byte-identical.

| Source | Cars changed / surveyed | Sets changed | Pairs changed / consecutive | Changed layer transitions |
| --- | ---: | ---: | ---: | ---: |
| FH1 | 167 / 170 | 324 | 978 / 985 | 2,528 |
| FM4 | 545 / 551 | 1,068 | 3,462 / 3,484 | 8,966 |
| Total | 712 / 721 | 1,392 | 4,440 / 4,469 | 11,494 |

The 11,494 changes comprise 4,440 Player Exterior, 6,718 other
full-width player and 336 AI transitions. In Exterior, 4,362 now use
both HT endpoints, including all ten previous idle overrides. Another
88 change within the adjacent fade constraints. Of the remaining 19,
six are the unordered Mercedes pairs above and 13 already have
both ends fixed by neighbouring fades. The unchanged cars are
BMW_30CSL_71, BUS_TOUR_12, KEN_T440_12, NIS_Fairlady432Z_69,
PON_SolsticeGXP_09, SAT_SkyRedline_07 and the Volt, Leaf and Tesla
Roadster. The ten earlier idle cases retain their first intervals on
MAZ_RX7_97 (B 799–1000), AST_V12Zagato_12, DET_Pantera_71,
FER_599XX_10, FER_FXX_05, MAS_MC12Corsa_08, SAL_2_S7_03,
VOL_S60R_04, MER_63_SauberC9_89 and VW_KarmannGhia_67.

For each original pair in Player Exterior, sample both complete voice
curves at integer RPM from the floor of the earliest start through
the ceiling of the latest end across the HT, before and after windows.
Compare `_voice_gain(0, curve_at_many(...))` with the original HT
branches above, including original neighbours and incoming precedence.
Use unit recording and emission gains to isolate the transition.
Average squared amplitude error equally across the two voices and RPMs
of each pair, then equally across pairs and take the square root.
Widths are arithmetic means in RPM. These are normalized gain errors,
independent of recording loudness or phase.

| Exterior sample | Pairs | Width before → after | RMS error before → after |
| --- | ---: | ---: | ---: |
| All | 4,469 | 545.69 → 258.11 | .18673 → .07370 |
| FH1 | 985 | 535.65 → 265.43 | .18436 → .07279 |
| FM4 | 3,484 | 548.53 → 256.04 | .18739 → .07395 |
| DOD_ChargerSRT8_06 | 8 | 516.34 → 250 | .16957 → .06378 |
| Six Panoz exhaust users, B0/B1 | 6 | 794.98 → 250 | .21169 → .04344 |
| POR_CarreraGT_03 | 6 | 488.05 → 250 | .16569 → .06355 |
| MAZ_RX7_97 | 6 | 528.05 → 241.83 | .19531 → .08883 |
| HON_CRZ_11 | 8 | 467.71 → 250 | .15676 → .06677 |

The exact `8N3_PanozGTLM_Exh_HT.xml` is shared by CHR_300C_08,
CHR_JeepGCSRT8_09 and _12, DOD_ChallengerSRT8_09, DOD_ChargerSRT8_06
and _12. All six B0/B1 transitions move from 1915.06–2710.04 to
2188–2438 in the two full layers. Their AI layers omit B1.

**Coverage.** Check every RPM layer at 1 RPM steps over
`vehicle_rpm_span` including overrun, both limits, the union of old
and new fade knots, their adjacent float32 values and interval
midpoints. Between knots the segments are monotone. A shared pair
has one full-gain voice at each end and positive gain throughout
the interior. No layer loses coverage or gains a third simultaneous
voice. Eighteen hybrid layers mix motor and petrol in both runs.
The four zero-idle motor sources (Volt, Leaf, Roadster and CR-Z)
keep their existing zero at the lower boundary through 1 RPM.
All other cars have player and AI coverage throughout. No unordered
RTPCs, bank validation errors or unresolved VSVH events in either run.
The minimum summed squared gain in continuously covered petrol-only
layers stays .69435 with unit voices. This retains DSF's own fade shapes,
including its linear first fade.

**Hybrid pitch.** In `electric_sound._pitch_layer` each petrol voice
gets its recording RPM as an exact zero-cent point. Moving the handoff
off that RPM can omit the point from the motor grid. On the CR-Z the
2028 RPM petrol voice then had a knot at 2028 between 1976.46 and
2035.63 while the 3500 RPM motor voice joined those two points directly.
Across all its voices this gave 0.5 cents maximum detuning. Include the
petrol recording RPMs in the hybrid layer's shared grid before adding
the motor. The motor then sees the same points. On the 10 RPM
`pitch_error` sweep maximum detuning stays 0.0 cents across all 721
cars and median maximum pitch error stays 5.6 cents. The bank size
change including pitch points ranges from −60 to +408 bytes, median
+216, total +149,868 bytes.

### Forza mixer maths (confirmed-static)

Decoded from `FH1 default.xex` and surveyed across all 721 cars (FH1, FM4 disc 1+2, FM4 DLC):

- **Per-loop linear amplitude** (`0x82bc4e68..0x82bc528c`):
  `G_channel = Loop.volume * w(t) * G_EmissionGroup`.
- **`ThreePointCurve::Eval`** (`0x82bad588`):
  `x = c_RPM * rpm_norm + c_Thr * throttle + c_PosTq * posTq - c_NegTq * negTq`, evaluated
  piecewise-linearly over `(x0, y0) -> (x1, y1) -> (x2, y2)` and clamped at the ends
  (`forza_audio.VolumeCurve` / `eval_volume_curve`).
- **ET overrides HT** (`0x82bcd048`, `0x82bc97ec`, `0x82bbe9b0`): when `<HarmonicTunings>`
  is present in `<car>_ET.xml` (718/721 roster cars; 714/717 Forza-sound cars), ET
  `<HarmonicTunings><EmissionGroup0..3><Volume><Gain>` overrides HT `<DSP><Volume><Gain>`.
  Group indices (`0x82bbea64`): `0 = EngineIntake`, `1 = EngineAmbient`, `2 = ExhaustL`,
  `3 = ExhaustR`. On the 3 cars without `<HarmonicTunings>` (`HYU_GenesisCoupe_10`,
  `MAZ_16_B09_09`, `sal_s281_06`), HT `<DSP><Volume><Gain>` is used (or identity `1.0` if
  absent).
- **`GlobalCarVolume`** (`0x82bc9348`, `0x82bc6458`): present on 721/721 cars, evaluated via
  `ThreePointCurve::Eval` and multiplied linearly across the whole car (`EngineVolume` is
  `0.80` on 717/717 Forza-sound cars).
- **Idle throttle difference (superseded below):** earlier PR #654 evaluated slot 0 at
  `throttle = 0` and slots `k >= 1` at `throttle = 1` (`A2_thr0`). Re-examination of `FUN_00552920`
  and Forza's mixer showed that baking a `throttle = 0 -> 1` step into static slot volumes created
  unphysical cliffs (`B1 - B0 >= 5 dB` on 410/717 cars, up to `+27.7 dB`) and doubled idle spread
  across the 41 vanilla/Forza pairs; see "Idle engine sound fixes" below for the uniform
  full-load rule (`throttle = 1.0` for all slots).

### Dynamic full-load RPM gain (#571, confirmed-static and offline, 2026-12-27)

**Why change the representation.** Sampling at recording RPM makes each
loop keep its gain throughout the handoff. At full throttle the product
of DSP and GlobalCarVolume (GCV) varies over RPM on 714/718 petrol cars,
by more than 1 dB on 659. The largest change between neighboring
recordings is 3.981 dB on `FER_599_06`. On `CHE_CamaroSS_69` exhaust
DSP falls from 1 to 0.3 by 1,164 RPM, before the first sample at 1,200.
A static volume misses that transition entirely.

**Routing in Driver.exe 1.04.** All 122 usable templates have six nested
Layer `vehicle_rpm` volume RTPCs, each with four points, parameter 0,
scaling 2. At `0x00c8b48d..b498` the reader takes a **u16** count,
subscribes at `0x00c8b4c6` and advances by 12 times the count at
`0x00c8b4cf..b4d6`. Each point is two floats and a u32 interpolation
type. The adjacent association arrays have **u32** counts. Resize the
existing arrays from the end of each object, then reparse. In addition
to association points, `same_structure` discounts only those nested
RPM volume point bytes on RPM crossfade layers. IDs, hierarchy, RTPC
fields, container volumes and other fixed sizes still have to match.

The Layer adds parameter 0 at `0x00c8bb51..bb62`. The voice ceiling
at `0x00c7593f..75954` acts on the sum, then `0x00c7597c..75994`
applies the fade. Keep the joint A+B upper-half mean-power anchor at
the recording RPMs. For each petrol-only set use its ET-over-HT DSP
gain and the car's GCV, with the same full-load inputs to
`ThreePointCurve::Eval` as the anchor. With `r` normalized over audio
idle to redline and clamped outside, the conversion is

```text
G(r) = DSP(r, 1) * GCV(r, 1)
P = max G(r)
Layer.y(r) = 96.3 * (G(r) / P - 1)
Sound = round_0.1(anchor + 20 log10(raw_rms * loop.volume * P / decoded_rms)
                  - exterior_ancestor)
```

The negative branch of scaling 2 inverts this to the amplitude ratio
`G/P`. Type 4 therefore interpolates linear gain. The peak is 0 dB on
the Layer. Keep positive Sound demand so it can cancel attenuation
away from the peak. Pre-capping Sound at the peak gave 0.255 dB RMS
A+B error in the headroom audit. A zero gain at a single RPM belongs
in the curve. A wholly silent set keeps the Sound floor.

**Sampling bound.** Project every source x onto normalized RPM as
`(x - c_thr) / c_rpm` at throttle 1 and zero torque inputs. A zero
RPM coefficient gives a constant. Include both ends, merge positions
indistinguishable as Wwise floats and preserve both sides of any step.
For `FIA_595_68` and `LOT_Eleven_56` the GCV has x0 = x1 = 0.5.
Eval returns 1 through that point, then starts the second segment at
0.85. Put the next value at the next representable RPM. The two
redline values are 0.70 and 0.77 respectively.

Between breaks let `t` run from 0 to 1. Both factors are linear, so
`G = (d + t Δd)(g + t Δg)`. Split at any interior stationary point
`t = -(g Δd + d Δg) / (2 a)` for `a = Δd Δg ≠ 0`. This captures
the peak. For the chord `C` with endpoints L and R,
`G/C - 1 = -a t(1-t)/C`. Its maximum magnitude is
`|a| / (√L + √R)²`, attained at `√L / (√L + √R)` for positive
endpoints. Bisect if that exceeds
`|10^(-sign(a) × 0.05/20) - 1|`. The tolerance is half a Sound
step (tenths of a dB at `0x00c7aa30`). The bound covers chord
approximation. Float serialization and the scaling lookup are checked
separately by playback. The largest measured curve error including
both was 0.049632 dB on `NIS_Skyline2000GTR_71`.

**Controls.** Only FH1/FM4 petrol sets without a motor take this path.
Hybrid motors share their layers with petrol voices. A petrol envelope
would also attenuate motor B by up to 3.135 dB on `LEX_CT200h_11` and
`TOY_Prius_11`, and 1.088 dB on `HON_CRZ_11` (#497). Those three,
`CHE_Volt_11`, `NIS_Leaf_11` and `TES_RoadsterS_11` kept identical
SBAK and VSVH bytes. FH4 direct instruments lack these ET fields.
All 757 resolved stock FH4 sources matched byte for byte on a common
template (227), including the four electrics.

No selected petrol loop or ancestor has a load-volume RTPC. Other
paths in those banks do (1,708 Sounds and 39 ActorMixers). Load
already drives the EQ bands. The low-RPM flag at `0x008b2589..25a7`
uses 1.1 times p40, and `0x00552f43..2faf` ramps and caps the
load contribution at unity. No independent torque inputs reach these
loops. Leave load, throttle and EQ behavior unchanged.

**Playback check.** Rebuild the 721 production manifest cars using the
recorded donors, RPM spans and loop durations, original ET/HT files,
cached WAVs and lookahead IMA. Compare serialized banks against
`93671415`. For the 41 sample-bank `handling_dsf.PAIRS`, use each
car's own donor (Scirocco 275 instead of 274). Evaluate 1,001 evenly
spaced RPMs from idle to redline. The reference uses continuous G
and the same decoded RMS, joint anchor and DSF fades. Pool squared
pre-fade dB errors for exterior petrol voices with positive fade
(2,522,867 samples across 718 cars). For each sweep sum independent
voice powers after the DSF fade, compare in dB where power is nonzero
and average the mean squared errors equally across cars. The uncapped
reference removes only the voice ceiling. Values below are RMS dB.

| Population | Active capped before | After | A+B capped before | After | A+B uncapped before | After |
|---|---:|---:|---:|---:|---:|---:|
| 718 including hybrids | 0.223595 | 0.029926 | 0.100886 | 0.021682 | 0.429270 | 0.415999 |
| 715 petrol only | 0.223810 | 0.029713 | 0.101048 | 0.021495 | 0.430158 | 0.416859 |
| 41 own-bank pairs | 0.246376 | 0.030553 | 0.251292 | 0.023093 | 0.566226 | 0.501246 |
| `CHE_CamaroSS_69` | 0.954104 | 0.037315 | 1.575973 | 0.034587 | 1.654269 | 0.125954 |
| `FER_599_06` | 1.088071 | 0.031661 | 0.117501 | 0.023506 | 0.117501 | 0.023507 |
| `FIA_595_68` | 0.490574 | 0.030769 | 0.144600 | 0.020946 | 0.144600 | 0.020946 |
| `LOT_Eleven_56` | 0.372361 | 0.026732 | 0.128168 | 0.017648 | 0.632450 | 0.624123 |

Capped sweep error fell on 681/718 and 38/41 pairs. Seven cars tied.
The largest increase was 0.006951 dB on `BMW_M6_13`. All 715 changed
banks passed serialization, reparse, structural comparison and lint.
The 1,430 set curves have 2/3/6 points minimum/median/maximum,
with counts 456/733/203/37/1 for lengths 2 through 6. Thus 38 sets
on 38 cars exceed four points (114 of 4,290 serialized Layer arrays).
SBAK sizes changed by −144 to +72 bytes, −57,816 total. These tests
exclude listener processing and mastering. Listening on unmuted
hardware remains open.

### Headroom and EQ safety (#571, confirmed-static and offline)

Of 11,346 petrol slots, 365 across 138 cars demand more than +1 dB
at recording RPM, 324 of them in the upper half. The rounded manifest
misses `CHE_CamaroZL1_12` at 6,017 RPM (+1.00574 dB). With independent
peak normalization, recording RMS cancels apart from encoding error.
Demand is approximately the anchor plus
`20 log10(source_peak × loop.volume × DSP × GCV / 0.97)`. On
`FER_360_99`, donor 150, A at 8,909 RPM has 13.326 dB crest factor,
+11.428 dB anchor, −6.650 dB target and −13.588 dB decoded RMS.
It demands +6.939 dB. Raising the PCM peak to 1 would recover only
0.2646 dB and still leave 280 slots over +1 dB before re-encoding.

The static-slot audit compared normalized A+B sweep power with each
vanilla template. Counts are cars below the indicated levels.
The thresholds describe the results and do not enter the conversion.

| Limit | 718 median | Below −1 / −3 dB | 41 pairs median | Below −1 / −3 dB |
|---|---:|---:|---:|---:|
| Per voice | −0.408 | 251 / 45 | −0.577 | 15 / 1 |
| Common car shift | −0.712 | 307 / 94 | −0.686 | 17 / 5 |
| Common set shift | −0.585 | 278 / 55 | −0.636 | 17 / 2 |

A car-wide shift lowers every recording for one voice's excess.
`FER_360_99` falls from −2.039 to −7.016 dB against vanilla.
Separate set shifts increase recording-point A−B RMS error from
0.735 to 1.066 dB across the roster. Keep the runtime ceiling.

ParametricEQ (`0x690003`) has three packed 17-byte bands.
`0x00cb2d30..2dc6` reads OutputLevel at payload **+51** into
the runtime parameter object at **+0x40**. Parameter 15 writes it
at `0x00cb2eb9..2ec4`. All 732 instances contain 0 dB.
`0x00cb2b9a..2bb3` computes `10^(0.05 × OutputLevel)` and
`0x00cb2850..2898` multiplies floating PCM without a local ceiling.
Even allowing −6 dB through the exterior bus chain, restoring all
demand could put isolated decoded peaks +0.746 dB above unity on
`FER_360_99` and +0.112 on `DOD_Dart_68`. Equal and opposite Sound
compensation would change the fade by `boost × (1 − mute_ratio)` dB.
Downstream clipping safety is unresolved. No EQ boost is applied.

### Original static rule (PR #654, superseded for petrol-only cars)

1. **Independent per-loop peak normalization:** before `encode_ima_many`, normalize every
   loop WAV independently to `PEAK_TARGET = 0.97` (matching vanilla DSF's median `0.968`),
   eliminating whole-set peak-crushing and maximizing IMA ADPCM SNR. Measure `wav_norm_rms`
   on the post-ADPCM decoded loop.
2. **Joint A+B upper-half anchor (`A2_thr0`):** for each set `s` and slot `k`, compute
   `forza_eff[s][k] = raw_rms[s][k] * loop.volume * dsp_gain(s, rpm_norm, thr) * gcv(rpm_norm, thr)`
   with `thr = 0.0` for `k == 0` and `1.0` for `k >= 1`. Compute one car-level `anchor_db`
   matching Forza's upper-half (`k >= len(slots) // 2`) `A + B` mean power sum to the
   template's Player Exterior upper-half `A + B` effective mean power sum (`slot_mix_info`).
   One car-level anchor preserves Forza's exact `A - B` balance and handles same-emission
   cars (e.g. `BUG_VeyronSS_11`) without double-counting power.
3. **Per-slot `Sound.volume`:** for each slot `k`,
   `target_eff = 20 * log10(forza_eff) + anchor_db`,
   `v_total = min(0.0, target_eff - wav_norm_rms_db)`,
   `v_sound = max(-96.3, round((v_total - anc_vol_ext) * 10) / 10)`. Write `v_sound` in place
   via `Bank.set_volume` onto every `Sound` of the slot (`same_structure` allows `Sound`
   initial volume to differ while keeping all container volumes strict).
4. **Neutralize `Layer` `vehicle_rpm` `param=0` RTPC:** in `retune`, set every point's `y`
   to `0.0` (preserving warped `x`, point count and interpolation) on all 732/732 template
   layer volume curves so they cannot double-attenuate or boost Forza's loops.
5. **Preview (`render_sweep`):** applies `Sound.volume`, ancestor volumes, `Layer` `param=0`
   RTPC (`db963_to_db`), and the `min(0.0, ...)` voice ceiling.

### Roster effect (offline-checked, 717 Forza-sound cars on top of PR #651)

| Metric (717 cars, A+B effective dB vs template) | Before (PR #651) | After |
| --- | --- | --- |
| Idle (`k = 0`) | med `-2.84`, p05 `-12.64`, p95 `+4.64`, IQR `4.70` (`-27.00..+14.50`) | med `-1.50`, p05 `-11.47`, p95 `+5.83`, IQR `7.00` (`-23.07..+11.99`) |
| Mid (`k = n//2`) | med `-1.42`, p05 `-5.54`, p95 `+1.69`, IQR `2.82` (`-17.71..+4.49`) | med `-0.68`, p05 `-3.65`, p95 `+1.98`, IQR `2.05` (`-12.63..+3.94`) |
| Redline (`k = -1`) | med `-1.66`, p05 `-4.94`, p95 `+1.69`, IQR `2.48` (`-7.46..+5.20`) | med `-0.22`, p05 `-2.97`, p95 `+1.83`, IQR `1.81` (`-5.54..+3.43`) |
| `A - B` redline error vs Forza | med `-1.16`, p05 `-7.42`, p95 `+5.17`, IQR `5.15` | med `-0.01`, p05 `-2.38`, p95 `+0.08`, IQR `0.09` |
| Crushed / ceiled `> 1 dB` | 548/717 cars (76.4%), 782/1,434 sets (**54.5%**) | 140/717 cars (19.5%), 366/11,330 slots (**3.23%**) |
| `Sound.volume` range | template values (`-20.0..0.0 dB`) | `-50.0..+5.0 dB` (2,984/11,330 positive slots cancelling `-5..0 dB` ancestors) |

41 vanilla/Forza sample-bank pairs (`handling_dsf.PAIRS`, port on its own vanilla car's
bank, `A+B` effective dB vs that vanilla bank):

| Pair metric (41 pairs) | Before (PR #651) | After |
| --- | --- | --- |
| Idle | med `-3.06`, p05 `-15.94`, p95 `+2.62`, IQR `5.98` | med `-1.91`, p05 `-12.78`, p95 `+5.98`, IQR `10.84` |
| Mid | med `-1.65`, p05 `-6.80`, p95 `+1.25`, IQR `1.87` | med `-0.76`, p05 `-3.80`, p95 `+1.83`, IQR `1.54` |
| Redline | med `-2.20`, p05 `-5.42`, p95 `+1.47`, IQR `3.02` | med `-0.59`, p05 `-3.55`, p95 `+1.30`, IQR `2.03` |

Showcase cars (`A+B` vs template at idle / mid / redline, and redline `A - B` balance):

| Car (template) | Before I / M / R (dB) | After I / M / R (dB) | Redline `A - B` (Before → After; Forza / Tpl) |
| --- | --- | --- | --- |
| `DOD_ChargerSRT8_06` (176) | `-9.98 / -1.27 / -0.99` | `-1.97 / -0.66 / -0.73` | `-3.45 → -0.86` (`-0.87` / `-0.79`) |
| `POR_CarreraGT_03` (182) | `-3.26 / -2.48 / +0.19` | `-5.99 / -2.46 / +1.38` | `-4.99 → -3.16` (`-3.20` / `-3.77`) |
| `NIS_370Z_10` (227) | `-20.85 / -8.27 / -1.44` | `-15.81 / -6.03 / +1.12` | `+4.02 → +2.32` (`+4.15` / `-0.11`) |
| `JAG_XKRS_12` (207) | `-1.11 / -2.87 / -0.91` | `+0.68 / -1.62 / +0.96` | `-6.71 → -10.14` (`-10.07` / `+1.07`) |
| `BMW_E46M3_05` (227) | `-4.84 / -3.51 / -3.28` | `-0.71 / -1.50 / -2.00` | `+4.44 → -0.02` (`-0.05` / `-0.11`) |
| `MAZ_RX7_97` (274) | `-8.83 / -1.48 / +1.19` | `-4.67 / -1.78 / +0.65` | `-0.43 → -2.89` (`-2.90` / `+0.62`) |
| `BUG_VeyronSS_11` (279, EngAmb×2) | `-16.55 / +2.09 / -2.75` | `-7.83 / +3.75 / -0.94` | `-1.90 → 0.00` (`0.00` / `-1.02`) |

## Idle engine sound fixes (Part of #571, Fixes #650, Fixes #548)

An offline audit of all 717 Forza-sound cars in `out/build` (prompted by broken idle on
`MAZ_RX7_97` and quiet/missing idle on `DOD_ChargerSRT8_*`, `BMW_M3E30_91`, `AUD_R8GT_11`,
`SUB_WRXSTi_*`) isolated five distinct bugs, each decoded statically from `FH1`/`FM4 default.xex`,
`Driver.exe`, and the Xbox 360 XMA2 format:

1. **Exhaust/Intake `L0` vs `L3` HT selection (confirmed-static, `FH1 default.xex`
   `0x824d688c..0x824d68ac` → `0x82bccac4..0x82bccaec` → `0x82bcb180..0x82bcb1d0`;
   `FM4 default.xex` `0x823d388c..0x823d38a4` → `0x82a859bc..0x82a859e0` → `0x82a801f0..0x82a8023c`):**
   - In both FH1 and FM4, the car audio info builder writes **literal `3`** unconditionally into
     the intake/exhaust HT level fields (FH1 `+0x58`/`+0x60` → audio `+0x3a08`/`+0x3a0c`; FM4
     `+0x54`/`+0x5c` → audio `+0x3998`/`+0x399c`), which are the only non-constructor writers of
     those fields in either binary. (`EngineAmbient` always reads `L0`; `EngineIntake` and
     `Exhaust` always index `L3`.) The three SQL stock-level queries (`FH1 0x824d663c..0x824d67ec`)
     compute only a normalized dynamic DSP upgrade delta float at `+0x54` (0.0 for stock cars;
     consumed by `0x82bb9660`).
   - Across all 1,491 ET files (807 FH1 + 501 FM4 disc + 183 FM4 DLC), `Exhaust`/`EngineIntake`
     have `117`/`112` `NA.xml` at `L0`, `76`/`76` at `L1`, `43`/`43` at `L2`, and **`0`/`0` at
     `L3`**.
   - **Rule (`engine_sound.EMISSION_LEVEL`, `_resolve_upgrade_ht`):** read `L0` for
     `EngineAmbient` and `L3` for `Exhaust` and `EngineIntake` (falling back to `L0` only if an ET
     omits `L3`). Across the 717 cars in `out/build`, **41 cars** change HT: **39** gain a real
     `Exhaust` HT instead of `NA.xml` (including `BMW_M3E30_91`, `AUD_R8GT_11`, `BUG_VeyronSS_11`,
     `FER_12_333SP_98`, `FER_599_06`, `AUD_RS6_03`, `TVR_TuscanS_01`, `TVR_Sagaris_05`,
     `SAL_S7_04`, `JAG_XJ220_93`), and `AUD_2_R15TDI_09` / `AUD_2_R15_11` switch from gasoline
     `10N3_Shelby_R15_Exh_HT.xml` (`L0`) to V10 diesel `10D3_R15_Exh_HT.xml` (`L3`).

2. **Discontinuous `throttle = 0` step baked into slot 0 (confirmed-static, `Driver.exe`
   `FUN_00552920 0x00552f62..0x00552fc0`, `FUN_008b2370 +0xb5`, 122 vanilla templates;
   `FH1 0x82bc6120`, `0x82bad588`):**
   - DSF forces `vehicle_engineload = 1.0` both at idle (`rpm < 1.1 * p40`) and at full throttle;
     0 of 122 vanilla templates have `Volume(vehicle_engineload)` RTPCs (load only drives the
     3-band Parametric EQ `0x690003`).
   - Evaluating `dsp_volume` and `global_volume` at `throttle = 0.0` for `k == 0` and `1.0` for
     `k >= 1` baked a discontinuous step cliff into static slot volumes (up to `+24.6 dB` between
     identical recordings on `SAL_S7_04`, `B1 - B0 >= 5 dB` on 410/717 cars) and crushed `A0` by
     up to `-21 dB`.
   - **Rule (`_apply_volume_mix`):** evaluate `dsp_curve(rpm_norm, 1.0)` and `gcv_curve(rpm_norm,
     1.0)` uniformly across all slots `k = 0..n-1`. `A0` median (`-27.74 dB`) lands within `0.6 dB`
     of vanilla (`-28.37 dB`), and `B1 - B0 >= 5 dB` drops from `410` to `99 / 717`.
   - **41-pair actual-crossfade idle comparison (vs own vanilla bank):** IQR narrows `10.16 → 7.73
     dB` and mean absolute error improves `5.55 → 5.08 dB`, while median error shifts `-1.97 →
     +1.20 dB` and median absolute error rises `4.57 → 5.12 dB` (19/41 pairs worsening in `|err|`).
   - **Offline peak headroom:** in an unnormalized mono sum after `-3 dB` exterior parent bus gain,
     4/717 cars exceed `1.0` peak at idle (up from 1/717 before): `KEN_T440_12` (`1.310`),
     `FOR_TaurusSHO_10` (`1.202`), `BUS_TOUR_12` (`1.112`), and `FOR_F350SuperDuty_08` (`1.012`).
     All four are single-emission FH1 traffic vehicles whose Set A and Set B play identical
     phase-locked WAVs (summing coherently by `+6 dB` in mono; in game Set A and Set B run on
     separate 3D emitters with attenuation and master limiting).

3. **Forza `rpm_min` cutoff ignored on slot 0 (confirmed-static, `FH1 default.xex`
   `0x82bc4f00..0x82bc4f34`):**
   - Forza stops/mutes any loop when `audio_rpm < loop.rpm_min` or `> loop.rpm_max`. Across all
     3,945 HTs (3,591 FH1/FM4 disc + 354 FM4 DLC; 66,778 loops: 60,992 disc + 5,786 DLC),
     `pitch == 1.0` on 100% of loops and `pitchMin == 1.0` on 66,777 of 66,778 (`0/60,992`
     exceptions on discs; only FM4 DLC `5T3_TurboDeep_959_Int_HT.xml` wavebank index 3 has
     `pitchMin="0.653000"`).
   - Some Forza emissions start well above idle (`rpm_min > audio_rpm_idle`) while the car's
     other emission carries idle. Previously DSF kept slot 0 at full gain down to `0 rpm`
     (732/732 vanilla slot-0 crossfades have 3 points `[(0, 255, 9), (R0, 255, 4/7), (R1, 0, 9)]`),
     pitching those loops down by 1–2+ octaves (`0.21..0.50×`) at idle.
   - **Rule (`_eligible_slot0_sounds`, `_apply_slot0_rpm_min`, `retune`, `build_sound`):** when
     one set's slot 0 has `rpm_min > idle` and the other set covers idle (`rpm_min <= idle`),
     apply the cutoff `(min(rpm_min, R0 - 1.0), 0.0, 1)` (`AkCurveInterpolation_Sine`) ONLY to
     slot-0 `Sound` objects whose every Switch branch (e.g. Player `audio_mode` + `cameratype`)
     also plays an idle-covering set. Across all 122 vanilla templates, Wwise AI mode
     (`audio_mode=0xa34e9eb1`) has Set B only (`0` Set A sounds), so Set B's AI Sounds are never
     muted (`0 / 717` AI-muted cars, including `SMA_ForTwo_12` on template 249). Never mutes both
     sets (only hybrid `LEX_CT200h_11` has both `rpm_min > idle`; tracked under #497). Applied to
     `167 / 717` cars; `A pitch_main min < 0.50` drops `137 → 49`. `pitch_ranges` computes
     `pitch_main` over active (`gains.max(axis=0) > 0.01`) columns.

4. **Xbox 360 XMA2 frame-boundary loop clicks (confirmed-static, offline-checked):**
   - Forza FSB4 subsongs are Xbox 360 XMA2 (512-sample MDCT frames; `samples % 128 == 0`).
     Decoding from sample 0 starts from zero overlap-add state and ends at frame truncation,
     producing boundary steps up to `0.42` (`142%` of RMS on `VW_PoloGTI_11` / `EngB_01463`,
     `0.069` / `67%` of RMS on `MAZ_RX7_97` `Exh0_01006`, `0.275` on `MER_SLSAMG_11`). When
     `seamless()` started at sample 0 (or returned early when `len(x) <= max_seconds`), it
     blended across that cold-start step and left clicks at the loop wrap.
   - **Rule (`seamless`):** always cut from the continuous interior past `margin = max(512, xf)`
     (skipping the cold first XMA2 frame and ensuring `pre = x[start - xf : start]` is exact
     continuous audio preceding `x[start]`), pick `start` at the calmest sample
     (`argmin(|x| + |dx|)`) in `[margin, margin + 1024]`, search one physical 4-stroke cycle
     (`120.0 / loop.rpm` seconds = 2 crank revolutions, at least `fade`), crossfade the
     best-correlating tail into `pre`, and enforce `len(out) <= int(max_seconds * rate)` strictly
     even for short `max_seconds`.
   - Across all 717 cars (11,330 loops), IMA-decoded wrap jumps `>= 0.05` drop from `2,254 → 111`
     (`-95.1%`), `A0 >= 0.05` from `121 → 8`, and `B0 >= 0.05` from `34 → 1`.

5. **Wwise curve lower-endpoint clamp (`#650`, confirmed-static, `Driver.exe 0x00c65970`):**
   - `CAkConversionTable::Convert` clamps `x <= points[0][0]` to `points[0][1]`. `warp()` and
     `warp_many()` previously extrapolated linearly below `points[0][0]`, distorting `render_sweep`
     and curve warping below the lowest knot. Both now clamp `x <= points[0][0]` to `points[0][1]`.

### Roster effect (offline-checked, 717 Forza-sound cars vs `out/build`)

All 717 banks rebuilt from `out/build`'s exact `(game, template, max_seconds, package)` with
production VO3D `engine_rpm = (p40, p42, p364)` pass `Bank.validate()`, `same_structure()`, and
`lint_bank()` with `0.0` cents detune and `0` AI-muted cars:

| Metric (717 Forza-sound cars) | Before (`out/build`) | After |
| --- | --- | --- |
| `A0` effective dB (med / p05) | `-32.81 / -47.62` | `-27.74 / -39.98` (vanilla med `-28.37`) |
| `B0` effective dB (med / p05) | `-20.10 / -31.29` | `-15.22 / -24.19` |
| `A+B` actual idle effective dB (med / p05) | `-18.85 / -28.34` | `-14.84 / -22.54` |
| `B1 - B0` dB (med / p95 / max) | `+5.82 / +15.60 / +27.65` | `+1.04 / +8.28 / +17.03` |
| `B1 - B0 >= 5 dB` / `>= 12 dB` | `410` / `73` | `99` / `10` |
| `A0` IMA seam jump (med / p95 / `>= 0.05`) | `0.021 / 0.086 / 121` | `0.005 / 0.022 / 8` |
| `B0` IMA seam jump (med / p95 / `>= 0.05`) | `0.007 / 0.044 / 34` | `0.003 / 0.010 / 1` |
| All slots IMA seam `>= 0.05` (11,330 slots) | `2,254` | `111` (`-95.1%`) |
| `A pitch_main` min `< 0.50` / `B < 0.50` | `137` / `33` | `49` / `30` |
| `slot0_rpm_min` applied / AI idle muted | `0` / `0` | `167` / `0` |
| `L3` HT changed / gained Exhaust from `NA.xml` | `0` / `0` | `41` / `39` |
| Unnormalized idle peak (`-3 dB` bus) `> 1.0` | `1` | `4` (4 single-emission traffic vehicles) |
| `pitch_error` (med / max cents) / `detune` | `5.4 / 12.6` / `0.0` | `5.6 / 12.6` / `0.0` |

Showcase cars (`sweep_new.wav` idle RMS and idle-vs-mid dB, `B1 - B0`, `A0`/`B0` IMA seam, AI idle gain):

| Car | `A0` eff (dB) | `B0` eff (dB) | `B1 - B0` (dB) | Seam `A0 / B0` | `sweep_new` idle RMS (`idle/mid` dB) | AI idle |
| --- | --- | --- | --- | --- | --- | --- |
| `MAZ_RX7_97` | `-39.7 → -32.3` | `-21.0 → -20.7` | `+7.5 → +7.2` | `0.006→0.005 / 0.069→0.003` | `0.066→0.073` (`-11.3 → -8.0`) | `255` |
| `DOD_ChargerSRT8_12` | `-24.0 → -19.6` | `-38.5 → -27.8` | `+27.6 → +17.0` | `0.042→0.005 / 0.012→0.005` | `0.045→0.089` (`-13.3 → -8.5`) | `255` |
| `DOD_ChargerSRT8_06` | `-24.6 → -21.1` | `-26.4 → -24.2` | `+15.8 → +13.6` | `0.042→0.005 / 0.012→0.005` | `0.057→0.084` (`-11.8 → -8.8`) | `255` |
| `BMW_M3E30_91` | `-41.2 → -34.3` | `-36.1 → -12.3` | `+25.5 → +0.6` | `0.009→0.001 / 0.010→0.001` | `0.016→0.224` (`-22.4 → +1.4`) | `255` |
| `AUD_R8GT_11` | `-36.1 → -24.2` | `-36.1 → -17.2` | `+15.8 → -1.0` | `0.026→0.011 / 0.026→0.003` | `0.017→0.095` (`-23.5 → -6.6`) | `255` |
| `SAL_S7_04` | `-27.7 → -20.8` | `-38.1 → -16.7` | `+24.6 → -3.2` | `0.005→0.005 / 0.013→0.003` | `0.030→0.147` (`-16.9 → -2.3`) | `255` |
| `MAZ_55_787B_91` | `-32.3 → -24.1` | `-36.1 → -14.6` | `+24.6 → +3.1` | `0.004→0.007 / 0.004→0.009` | `0.013→0.162` (`-22.3 → -0.5`) | `255` |
| `TVR_TuscanS_01` | `-41.0 → -38.2` | `-41.0 → -18.8` | `+12.9 → +1.9` | `0.014→0.018 / 0.014→0.006` | `0.011→0.092` (`-24.8 → -7.3`) | `255` |
| `BUG_VeyronSS_11` | `-29.3 → -26.1` | `-29.3 → -8.9` | `+17.3 → -5.3` | `0.005→0.012 / 0.005→0.003` | `0.047→0.308` (`-15.3 → +3.4`) | `255` |
| `FER_12_333SP_98` | `-16.9 → -13.2` | `-16.9 → -20.4` | `+5.2 → +3.6` | `0.057→0.008 / 0.057→0.003` | `0.186→0.066` (`-1.5 → -8.4`) | `255` |
| `LAM_GallardoLP570_11` | `-43.1 → -37.4` | `-18.3 → -11.8` | `+0.9 → -5.6` | `0.369→0.004 / 0.005→0.002` | `0.063→0.134` (`-7.4 → -3.4`) | `255` |
| `MER_SLSAMG_11` | `-49.6 → -37.8` | `-18.9 → -9.9` | `+0.7 → -8.3` | `0.064→0.003 / 0.275→0.001` | `0.074→0.241` (`-9.3 → +0.5`) | `205` |
| `VW_PoloGTI_11` | `-34.1 → -29.1` | `-20.6 → -15.1` | `+7.6 → +2.1` | `0.426→0.014 / 0.004→0.001` | `0.096→0.172` (`-5.9 → -3.4`) | `249` |
| `SUB_WRXSTi_11` | `-59.5 → -55.5` | `-12.8 → -12.9` | `-1.7 → -1.6` | `0.009→0.001 / 0.004→0.000` | `0.174→0.192` (`+0.9 → -0.4`) | `255` |
| `MCL_F1_93` | `-42.1 → -34.6` | `-39.1 → -27.7` | `+21.1 → +9.6` | `0.025→0.022 / 0.015→0.007` | `0.012→0.038` (`-23.8 → -13.6`) | `255` |
| `SMA_ForTwo_12` | `-22.3 → -18.4` | `-28.3 → -26.6` | `+1.8 → +0.0` | `0.004→0.003 / 0.007→0.004` | `0.070→0.113` (`-9.4 → -4.9`) | `255` |

## Idle handoffs and IMA pulse errors (#571, #461)

### The RX-7 idle interval (confirmed-static)

In FH1 `0x82bc4f00..0x82bc4f34` the active interval is the HT's
`[rpm_min, rpm_max]`. The records are 0x20 bytes each. For the first loop,
`0x82bc4f38..0x82bc4f50` reads the next record's minimum at +0x28. For the
second, `0x82bc4f54` reads the previous maximum at −0x10. The blend fractions
at `0x82bc4f9c..0x82bc4fc4` use these two endpoints. The recording RPM at
+0x0c enters pitch separately at `0x82bc5008`.

FH1 MAZ_RX7_97 uses the RX-8 ambient bank and `2RT2_RX7_Exh.fsb`. Its first
two ExhaustL records give (min, sample, max) of (500, 1000, 1000) and
(799, 1185, 1514). The old B0 fade ran from 999.79 to 1185.03, effectively
all past the point where Forza had already finished with B0. The new B0
and B1 transition runs from 799 to 1000. At 1000 the respective Wwise
gains are 0 and 255. B1 then holds 255 to the original peak, preserving
the B1/B2 transition. The DSF template still supplies interpolation shapes.
The extra plateau point costs 12 bytes per layer (v48 association count
followed by float x, float y, u32 interpolation). Reparse before remapping
IDs so all reference offsets include this point.

The original idle-only rule applied when the idle loop covered the lower end, its maximum was
at or below its recording RPM, and both original HT neighbours with a
positive overlap survived in this layer. "Retained HT handoff intervals"
above generalizes that rule. HT order precedes filtering.
FER_F430Scuderia_07, for instance, mutes indices 1..3. Its index 4 at
3300 RPM cannot stand in for index 1 when reading those bounds. Retain
the 0-cent knot even if it lies beyond the audible interval, since
`sound_rpm` uses the crossing to identify a slot. DET_Pantera_71 A0
stops at 1084 but crosses zero at 1520.

### Wwise IMA slope overload (confirmed-static, offline-checked)

The 64-sample Wwise block starts with an exact predictor and a fresh
index. In the M3 E92 B3 loop at 3279 RPM the largest error is at sample
12114, offset 18 within a block. The normalized PCM goes from −0.187 to
−0.055, +0.354, +0.714. The previous encoder decodes to −0.184, −0.150,
−0.077, +0.080. Its step had shrunk during the quiet lead-in. The large
error repeats with exhaust pulses. The loop wrap here is only 0.0023.

`wwise_bank._lookahead_blocks` uses the decoder's own reachable deltas.
At index i the largest is `(15 * STEPS[i]) >> 3`. For each PCM slope take
the lowest index that can span it, saturating at the last table entry.
Work backwards inside the block with `need[k] = max(need[k], need[k+1] - 8)`
because +8 is the largest IMA index adjustment. Try an alternative path
starting at least that high and raising each magnitude just enough to
reach the following required index. Predictor error makes this only a
candidate. Decode both paths and replace a block only for strictly lower
squared error and no larger peak absolute error against the s16 input.
On the last block also require a non-increasing absolute loop step.
All existing accelerated kernels are unchanged.

### Roster and listening (offline-checked)

Local runs in `out/audit/{before,final}` used the 721 production choices
of game, package, template, cap and VO3D (40, 42, 364), rebuilding the
717 Forza banks against b0cea089 and this change. The Leaf, Volt, CR-Z
and Tesla Roadster retained host audio in this survey (#497). The three additional FM4
versions of the FH1 RX-7, E30 and E92 are outside these counts. Decode
each SBAK WEM, compare with the same peak-normalized bank-rate PCM and
run `render_sweep` at full load with seconds (1, 4, 0.5, 2, 0.5).
Preview gains use straight lines between knots. These are offline
comparisons, with no live Wwise EQ, camera mix, traffic or gear events.

| Measurement | Before | After |
| --- | ---: | ---: |
| Loop peak absolute error, median / p95 / maximum | .0850 / .3765 / .9750 | .0637 / .2720 / .6479 |
| Error at sample 63 of blocks, p95 of per-loop maxima | .1769 | .1250 |
| Median loop signal-to-noise ratio (dB) | 36.43 | 36.66 |
| Absolute wrap ≥ .05 / maximum | 111 / .376 | 107 / .180 |
| Player idle median / minimum (dB, A+B power) | −14.83 / −29.53 | −14.83 / −29.53 |
| AI silent at idle / silent 50 ms sweep windows | 0 / 0 | 0 / 0 |
| B1−B0 ≥ 5 dB / median (dB) | 99 / 1.04 | 99 / 1.04 |
| Largest adjacent 1 RPM change in preview power (dB) | .138 | .138 |
| Worst pitch error / within-layer detune (cents) | 12.6 / 0 | 12.6 / 0 |

All 11,330 slots on all 717 cars improved in signal-to-noise ratio.
The table compares floating PCM before s16 rounding. Two peak errors
increased by less than one s16 unit on that scale (GUM_ApolloS_10 A6,
LAM_MiuraP400_67 B1). No decoded wrap grew. Of the remaining 107 large
steps, even the most extreme is at the 85.1st percentile of its own
loop's absolute adjacent differences. A large step alone does not show
an audible click. The largest DC offset (FOR_SVTRaptor_12 B3, −.2011)
is present before IMA. No DC filter or gain correction was added.

Only ten cars changed handoff timing, each adding 36 bytes with at
least 0x10b90 bytes of prior NONR headroom. They are MAZ_RX7_97,
AST_V12Zagato_12, DET_Pantera_71, FER_599XX_10, FER_FXX_05,
MAS_MC12Corsa_08, SAL_2_S7_03, VOL_S60R_04, MER_63_SauberC9_89 and
VW_KarmannGhia_67. Idle level moved by at most .033 dB over all cars.
Independent vgmstream decodes matched sample for sample for the RX-7,
E30, E92, SLS and Pantera test WEMs. wwiser read the new RX-7 bank.
Median additional encoding time on those five cars was about 45 ms
per bank with acceleration (three alternating trials per path).

Listening to three repeats of the source and decoded loops, sweeps
and isolated coding errors showed a much quieter tick in the E92 B3
error track (.634 → .128 peak, 27.79 → 34.04 dB SNR). E30 B6 improved
from .264 to .198, M3 GTR B5 from .021 to .017. FH1 RX-7 B0 improved
from .263 to .117. Its strongly pulsing rasp at idle is in both source
channels and remains audible. FM4's RX-7 1990, 1997 and Spirit R use
the smoother RX-8 exhaust recording instead. Other checks included
CHE_3_CorvetteC5R_04 A6 (worst old peak, .975 → .549), CHE_CorvetteZ06_06
A6 (worst new peak, shared with HOL_HSVw427_09), MER_SLSAMG_11 B7
(wrap .376 → .158), BMW_M5_12, AUD_2_SportQuattro_86, CHR_PTCruiser_04
and MCL_MP412C_11. The latter's B2 transient is also in the decoded
source. Whole sweeps sound much closer than the isolated errors do.
Whether these changes resolve the driving report needs unmuted in-game
listening. The 99 large slot-level differences remain open under #571.

## Routes, ranked

1. **(a) Media swap into a host bank, with curve retune.** Done, offline, and in the build (below).
   - Keep a vanilla sample bank's HIRC. Put Forza EngAmb loops into set A and Exh loops into set B: 8 loops each, chosen to minimise the largest rpm step (at most about 1.4×).
   - Re-encode to IMA ADPCM with our own encoder (38 dB SNR re-encoding vanilla media; 0.25 s per loop).
   - Recompute the pitch curves for the Forza rpms on x points shared by the loops of each crossfade layer; warp the crossfades and the other `vehicle_rpm` curves from the template's recording rpms onto the new ones ("Pitch and crossfades").
   - Set VSVH+94/98 to the Forza idle/redline, so bank rpm equals Forza rpm.
   - Give the bank, all 177 objects, the layers and the media fresh FNV IDs, and patch the VSVH event IDs to match.
   - Size: SBAK changes by -0x3700..+0x2F5C against its host (RX7 and 370Z +0x1C4B / +0x2F5C on 227, the FM4 RX7 -0x36E4 on 147), with a 1.1 s loop cap (`--max-seconds` trades size against seam crossfades).
   - Risks:
     - nothing heard in game yet;
     - Forza has no off-load loops (DSF's sets don't need one);
     - shared global layers (whine) stay the template's; the engine-type switch now follows the Forza engine.
   - Integrated into `port_car`/`port_batch`; what is left is in-game listening verification (#202, #571).
2. **(b) Programmatic bank.** The parser handles every object type the vehicle banks use and rebuilds all 150 byte-identically. The practical version is to extend the template by cloning Sounds and layer entries, which would allow all 13–17 Forza points or a third (intake) set.
   - About 1–2 days; worth it only if (a)'s 8 loops per set sound too coarse.
3. **(d) Granular (GRBK).** The format is known, but grains would have to be cut per combustion cycle from the Forza loops, it only plays for the local player, and only 19 vanilla cars use it.
   - Research effort of days, and a lower payoff. For ports on granular hosts, use (a) with a sample-bank sound host. `engine_sound.py apply` drops the GRBK.
4. **(c) Wwise authoring tool of the matching version (2010.x/2011.1).** Not offered by the current Launcher; it would need Audiokinetic to supply a legacy build, a licence for modding use, and a re-created DSF project (state, switch and RTPC names are now known by FNV). Not needed given (a).

## In the build (offline-checked)

`port_car.py` step 5 and every `port_batch.py` worker, on by default
(`--no-forza-sound` turns it off). Per car (`port_car.forza_sound_plan`,
`fit_forza_sound`, `src/dsfforza/convert/engine_sound.py`):

1. **Forza audio.** `<car>_ET.xml` → HT file per emission (`L0` for `EngineAmbient`, `L3` for
   `Exhaust` and `EngineIntake` per FH1/FM4 `default.xex`) → FSB bank, decoded once into
   `out/cache/sound/<game>/<bank>/` (each worker decodes into its own temporary folder and renames
   it, so parallel workers sharing a bank don't race). Set A takes EngineAmbient, else
   EngineIntake, else Exhaust; set B takes Exhaust, else the other two (`SET_EMISSIONS`). Some
   cars disable an emission with `NA.fsb` and use another available emission. Electric and
   hybrid sources also resolve the shared event as described in “Electric and hybrid cars”.
2. **Template.** `engine_sound.vanilla_index` (cached in
   `out/cache/sound/vanilla-banks.json`) lists the vanilla banks with the 370Z
   layout: two loop sets of 6 to 8 loops (Sounds with an rpm pitch curve)
   each, no GRBK, and no other embedded media under the two play events.
   122 of the 150 vanilla cars qualify. Out: the 19 granular cars, four banks
   without sample loop sets (123, 131, 289, 250), and five whose sets also
   hold a random container of 0.13 s idle grains pitched on the container
   (126, 129, 184: 7 grains; the Monaco 178 and 302: 16). Those grains would
   keep playing the template's engine at idle under the Forza loops; they
   are what the first survey counted as 8+14 and 15+15. No vanilla bank has
   more than 8 rpm loops per set. They are tried in the order of
   `host_select.rank(mode="sound")` (identity, engine, era), an explicit
   `--sound-host` first, at most three, then the 370Z 227 as the proven
   fallback. So a V8 gets a V8's bank, with its backfire pop, gear events and
   shared layers. The visual host's own bank is used when it is the best
   engine match; a granular host's GRBK is dropped.
3. **Loops.** Only audible (`volume > 0`) HT loops are read (`forza_engine`) and
   selected (`pick_loops`, "Muted HT loops"). As many as the template set has slots
   are picked; a car with fewer usable loops (the Durango: 5 Exh loops) gets the
   largest rpm gap split by a copy of its lower loop resampled to the gap's
   geometric middle, instead of duplicate loops at one rpm. The motor uses all eight
   recordings with the event's own regions.
4. **Pitch.** Curves and crossfades as in "Pitch and crossfades"; the VO3D's p596 becomes 0
   with the Forza bank, and the bank is built for the car's p40, p42 and p364.
5. **Engine type.** VSVH+4C from the Forza cylinder count and layout
   (`engine_type`: 4 cylinders and 2-rotor rotaries il4, flat-4 h4, 5 il5,
   6 v6 (vr6 for the VR6, h6 flat), 8 v8, 10 v10, 12 v12, W16 v8; electric
   keeps the template's).
6. **Fresh IDs** (`fresh_ids`). New ID = (spool ID << 22) | 22 bits of
   FNV-1(`dsfforza:<template>:<old id>:<salt>`), the salt counting up while
   the value is 0, one of the template's IDs, already given, or in the
   reserved set: every ID the 150 vanilla vehicle banks define or reference
   plus every bank, HIRC object, media and streamed-file ID of
   `WWiseDefault.pck` (9897 IDs; the AKPK bank lookup table points at each
   bank). Deterministic, and two cars in one build (different spool IDs)
   can't collide. The bank gets the name `dsfforza_<game>_<media>` in STID.
   (`remerge` rewrites spool IDs but not bank IDs; the old spool IDs were
   unique, so the IDs stay unique.)
7. **Budget.** Each candidate (template × loop cap 1.1, 0.8, 0.6 s) is
   installed and the full entry checked against its NONR buffer (0x6D000);
   the first that fits stays. If none fits, or the car's Forza audio can't be
   resolved, the clone keeps its host's (or `--sound-host`'s) VSRT and the
   reason goes to the log and the report.
8. **Outputs.** `batch-report.json` has per car `sound`: Forza or not (and
   why not), template, bank ID, SBAK size, loop cap, idle/redline, engine
   type, and per set the emission, FSB bank, loops used of available, their
   rpms, and two pitch ranges: `pitch` (every loop while its crossfade is
   above -40 dB) and `pitch_main` (the loudest loop at each rpm). Previews in
   `<out>/sound/<media>/`: `sweep_new.wav` (the new bank, idle → redline →
   idle, both sets at full load), `sweep_template.wav` (the template bank as
   it would play on this car), `wav/` (every new loop as the game decodes
   it), `report.json`, `SBAK.bin`, `VSVH.bin`. Writing preview WAVs is opt-in
   for `port_batch` via `--port "... --sound-previews"` (a `port_car` option, automatic on `port_car` when
   `--forza-sound-dir` is given). A worker whose sound step crashes is retried
   once with `--no-forza-sound`.

**Lint** (`upvh.py lint`, run on every car by `port_car`/`port_batch`;
also `engine_sound.py lint ARCHIVE --id N`):
- VSVH is 0x9C bytes with the spool ID at +0;
- the SBAK parses (v48) and rebuilds byte-identically, every Sound's offset
  and size point at its media, media are whole ADPCM blocks;
- every non-zero `EVENT_FIELDS` value is an Event of the bank, its actions
  are in the bank, and sets A and B play something in the bank;
- IDs across the archive: a `dsfforza` bank's own IDs (bank, objects,
  layers, media) appear in no other vehicle's bank and in no reserved ID;
  any other bank may share IDs only with banks giving them the same content
  (the masked rule above: clones and `--sound-host` copies share their
  template's bank, as vanilla cars do). All 150 vanilla cars pass;
- for a `dsfforza` bank also the rpm range rule and both loop sets present.

Build-time checks on top: `same_structure` against the template under the
ID map, `Bank.validate`, and the event check above, before a candidate is
accepted.

### The 40-car test build (offline-checked)

`uv run dsff port_batch build --dsf out/vanilla/Install/dngvehicles.sp
--list tools/batches/testdrive.txt --gui --out out/testdrive8 --jobs 10`
(30 min; one car rebuilt with `--resume` after the idle-grain rule, below):

- All 40 cars got their Forza sound, none fell back; all 40 pass lint,
  including the archive-wide ID check.
- 28 different templates; on 18 cars the template is the visual host's own
  bank. The 1.1 s loop cap fits everywhere: NONR 0x4DBC0..0x5D570 (limit
  0x6D000), SBAK 0x4648C..0x54FE0.
- The lint did its job once: the M3 E30's first build used template 126,
  whose set B also holds seven 0.13 s idle grains; the "no media but the rpm
  loops" check failed it, which led to excluding such templates (5 banks).
- The loudest loop at each rpm is pitched 0.65..1.5× on most cars. Outliers
  come from gaps in Forza's own loop tables: 0.41× near idle on the cars
  using `8N3_PanozGTLM_EngAmb` (Cuda, Charger Daytona, S5S Raptor, Agera:
  its lowest loop is far above idle), 0.45× with `8N3_PanozGTLM_Exh` (300C,
  Jeep), 0.36× on the M5 (`5T3_TurboHeavyAmb`), up to 1.97× on the TT RS
  and Focus RS500 (`10N2_SRT10_EngAmb` jumps from 529 to 1633 rpm). Worth a
  listen first.
- Per car: `batch-report.json` → `ok[].sound`; previews in
  `out/testdrive8/sound/<media>/`.

### Option: mixing the intake loops

Not done; documented as an option. Forza plays three loop sets at once
(EngAmb, Int, Exh); DSF has two emitters, and the build drops Int unless a
car lacks EngAmb or Exh. In `testdrive.txt` the Int bank is often another
engine's or a generic turbo intake (`5T3_TurboHeavyInt` on the Supra, 205
T16, Huayra, Focus RS500; `5T3_Turbo` on the RX-7), so for turbo cars the
intake carries much of the character, at HT volumes of 0.8–1.0 like the
other emissions.

How it would work (`build_sound`, set A): for each chosen EngAmb loop at rpm
r take the Int loop with the nearest rpm r_i, resample it periodically by
r_i / r (so it plays at r), cut it to the EngAmb loop's length with a
crossfaded seam (as `seamless` does), and add it at its HT volume relative
to the EngAmb loop before encoding. About 30 lines and no extra bank size.
Costs: a second seam per loop and two independently periodic signals in one
loop (a beat at the seam). Worth trying as `--forza-sound-intake` once the
plain swap has been heard in game; comparing `sweep_new.wav` with and
without it offline is the first step.

## Proof of concept (offline-checked)

```sh
uv run dsff engine_sound convert --car MAZ_RX7_97 --game fh1 --host 227 --out out/sound/MAZ_RX7_97
uv run dsff port_batch build --dsf out/vanilla/Install/dngvehicles.sp --car MAZ_RX7_97 --out out/sound/build \
    --jobs 1 --port "--mdxn-limit 0x2C0000 --damage --sound-host 227"
uv run dsff engine_sound apply out/sound/build/dngvehicles.sp out/sound/build/dngvehicles.forza-sound.sp \
    --spool 1 --sound out/sound/MAZ_RX7_97
```

Converted so far:
- `out/sound/MAZ_RX7_97`: FH1, onto the 370Z bank 227.
- `out/sound/NIS_370Z_10`: FH1, onto 227 itself.
- `out/sound/fm4_MAZ_RX7_97`: FM4, onto the CTS-V bank 147.

(These used the first ID scheme, plain FNV hashes; the build now uses the spool-ID namespace below.)

Each folder has `SBAK.bin`, `VSVH.bin`, `report.json`, `tree.txt` (RX7), `wav/` (every loop as the game will decode it), `sweep_host.wav` / `sweep_new.wav` (an offline render of idle → redline → idle through both sets' own pitch and crossfade curves) and `sweeps.png` (their spectrograms).

Checks (offline-checked):
- `wwise_bank.py check` parses every object to its exact size and rebuilds byte-identically. Every Sound's offset and size point at its media, and the media are whole ADPCM blocks. This passes on all 150 vanilla banks and the three new ones.
- `engine_sound.same_structure` confirms the new bank is the host's hierarchy under the ID map: same objects, order, sizes and fields; only curve points, media and IDs differ. A corrupted child reference is caught.
- The sweeps show unbroken harmonics through every crossfade. The RX7 has 2 orders per revolution (rotary), the 370Z 3 (V6).

Test archive (offline-checked): `out/sound/build/dngvehicles.forza-sound.sp`. It holds the RX7 as ID 1 on the Solstice GXP 278, with the Forza sound. The same build without the sound step is `dngvehicles.sp` (the RX7 with the vanilla 370Z sound), the A/B control. Both use the same `dngvehicles.lua`.
- NONR is 0x57D80 against the 0x6D000 limit.
- The VSVH has +0 = 1 and rpm range 800/8000, and its 19 event fields resolve in the new bank.
- SBAK is 16-byte aligned.
- `upvh.py lint` reports 0 problems.
- The batch build took 43 min at Idle priority; `apply` takes 3 s.

## Verifying in game (needs the user: no audio capture)

With a build of `tools/batches/testdrive.txt` (IDs 1..40 in its order;
`out/testdrive8` was the first) or of the full roster, whose list starts
with the same 40 cars at the same IDs (checked on `out/build`). Tracked in
#202:

1. **Does it load?** Spawn a few ports in free roam or the test drive: ID 32
   (370Z, template 227, its own model's bank), 3 (RX-7: rotary on an I4
   template), 30 (LFA: V10) and 19 (Durango: only 5 Forza loops). Silence
   means the bank load failed (`FUN_0048f780`); a vanilla-sounding engine means
   the template's media won (an ID problem).
2. **Fresh IDs.** In one session spawn a port and its template's vanilla car
   (370Z 32 next to vanilla 227; RX-7 3 next to vanilla 274 Scirocco): each must
   sound like itself, whichever loads first.
3. **Follows rpm and load?** Idle, a slow full-throttle pull to the redline
   in second, lift, idle. Compare by ear with
   `out/testdrive8/sound/<media>/sweep_new.wav` (and `sweep_template.wav` for
   what the template sounds like); check interior and exterior cameras
   (emitters A and B), and AI traffic using the port (the AI subset of loops).
4. **Things to listen for:** clicks at loop seams (loops over 1.1 s are cut
   with a 60 ms crossfade), a chorus or phasing in crossfades between loops,
   levels against vanilla cars (set gains match the template's loudest loop by
   RMS), and the low rumble tone of VSVH+4C (rotary/I4 vs V6 vs V8).
5. Earlier single-car test: the port (ID 1) of `out/sound/build/dngvehicles.forza-sound.sp`. Silence means the bank load failed (`FUN_0048f780`). Also spawn the vanilla 370Z (227) in the same session: each must sound like itself, which tests the fresh IDs.
6. **Objective check (proposal):** add WASAPI loopback capture to the host harness (e.g. Python `soundcard` or ffmpeg). Record a scripted rev and compare spectrograms against `sweeps.png`: the rotary's 2nd-order harmonic structure versus the V6's 3rd order tells the swapped sound from the host's without anyone listening. Without audio capture, nothing in the repo can yet confirm that the bank ID (0x27B29A12 for the RX7) is resident: `src/dsfforza/formats/minidump.py` only reads a .dmp file written earlier (`minidump.py crash.dmp [--stack N]`) and can't inspect a running game; that would need a memory read of the running process.
7. Then tune levels: the set gains are matched to the template's loudest loop by RMS, and Forza's per-loop HT volumes are kept.

## Open

- Everything in game (above; #202, #571). Nobody has listened to #461 or #571 in game yet
  (test VMs are muted); in particular, verify idle loudness, loop smoothness, and remaining
  Forza-authored idle steps (e.g. `DOD_ChargerSRT8_06`, `NIS_370Z_10`, `MCL_F1_93`) on unmuted
  hardware. Check the electric motor at launch and through each hybrid petrol onset (#497).
- Whether `vehicle_gear_direction` is ever set (no setter was found). (ParamIDs 1, 6 and 11
  are now resolved: `AKPLUGINID_PARAMETRICEQ` `0x690003` Bands 1/2/3 Gain; "Volume mixing (#571)".
  Forza's physics-to-audio RPM mapping is now confirmed-static; #548.)
- VSVH+4C is now set from the Forza engine; what the tone adds is not heard yet.
- Intake mixing (option above) and the right exhaust channel (ExhaustR, the right half of stereo subsongs) are not used.
- Templates come from the sound ranking. Their gear events stay. The template backfire pop
  (0.2 s of its engine) is disabled on motor-only cars.
