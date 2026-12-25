# Handling (VO3D) and generating it from Forza data

Updated: 2026-12-25

Static analysis of `Driver.exe` 1.04 and vanilla `dngvehicles.sp`, FH1/FM4 `gamedb.slt`
databases, and in-game dyno measurements. Evidence levels follow `dngvehicles.md`.

The goal is DSF-native arcade handling (grip, slides, assists, steering, gearing) placed
where DSF's fleet puts a car of those specs — not Forza physics in DSF units. The default
is DSF-first (`src/dsfforza/build/handling_dsf.py`, `port_car --handling dsf`): start from
the host's complete VO3D and change only what the fleet's rules or decoded engine maths
require. The older Forza-derived mapping remains behind `--handling forza`
(`src/dsfforza/build/handling.py`). Tools: `dsff handling_dsf loo|build`,
`dsff handling dump|build|apply`, `dsff handling_sim check|predict|pairs|archive`,
`src/dsfforza/harness/dyno.py`, and `tools/ghidra/ParamRefs.java`.
(Note: builds between `#169` and `#192` skipped Forza handling due to an `IsStock` rename
bug `#191`; all measurements here are from valid Forza-mapped builds.)

## How the engine loads handling (confirmed-static)

`FUN_008908A0` builds a `CVehicleSpecification` from a UPVH payload:

1. `FUN_008914F0(&DAT_0144D5AC)` copies the global default block into the
   spec. The block's 607 parameters sit at `0x0144D5AC + 0x2960`, which is
   the `.bss` address `0x0144FF0C` noted in `exe-vehicles.md`.
2. `FUN_0086C2C0(UPVH+0x14)` looks up a loaded VO3D resource by the
   hierarchy ID, which equals the spool ID. If there is one, `FUN_0088BE60`
   applies it.
3. Without a VO3D resource it builds `Vehicles\Configs\vehicNNN.VO3`
   (`FUN_0088D020`) and `FUN_0088BF50` reads up to 0x1800 bytes of that file.
   The file holds the same binary as the chunk, starting at the tag
   (`"VO3D"` or `"DVO3"`). It is not a text format and it carries no names.
   A loose file could therefore supply handling for a vehicle without a VO3D
   chunk (hypothesis, untested).

`FUN_0088BE60` checks the tag and calls `FUN_0088BD60(tag + 0xC, count)`.
That loop reads 8-byte records. It masks the first dword with `0x5555FFFF`,
which strips the `0xAAAA` fill and leaves the ID. A record `0xAAAAFFFF` ends
the list early. IDs below 0x25F are stored with
`*(u32 *)(block + 0x2960 + id * 4) = value`, so the value is copied as raw
bits. That is how the three bool IDs (239, 594, 604) hold the integer 1
(the float `1.4e-45` in a dump). Larger IDs are skipped.

The parameter block sits at spec + 0x310, so code that holds the spec reads
parameter `i` at `spec + 0x2C70 + 4 * i`. Code that holds the block reads it
at `block + 0x2960 + 4 * i`. Both bases appear in the scan below.

The defaults come from `FUN_0088AC20`, which writes 365 of the 370 typed
parameters with constants from `.rdata`. Evaluating its assignments gives
every default in the appendix. IDs 223 to 226 and 264 get no default, so
they stay zero. The type table at `0x00F3E450` says 367 float, 3 bool and
237 unused.

The VO3D resource vtable is `0x00E39654`. Slot 0, `FUN_0086C430`, registers
the payload through `FUN_0086C3A0`, which I have not read. The map is
probably keyed by the payload's leading u16, the field `clone_vehicle.py`
already patches (hypothesis).

## What the parameters mean

Three sources:

1. Code. `ParamRefs.java` found 447 functions with a displacement in the
   window. Those inside `0x00860000..0x008FFFFF` with a consistent base are
   the vehicle code. Their decompilation, annotated with parameter IDs and
   `.rdata` constants, gave the formulas below.
2. The spec printer `FUN_0088D9A0`. It prints mass (p0) and simulates a
   standing start with `dv = (2 * F - 0.25 * p13 * |v| - p509 * v^2) / p0`.
   Speed in gear comes from `FUN_008C28A0`, `v = ratio[gear] * p361 * p360 * rpm * pi / 30`.
   It times 0 to 27.78 m/s (100 km/h, though the label says 0-60 mph) and the
   402.336 m quarter mile, and caps speed at `p160 * 0.447`.
3. Data. I parsed all 150 VO3Ds and UPVH wheel tables and joined them with
   the game's Lua `vehicleStats`. I also paired 48 vanilla vehicles with the
   same model in FH1 or FM4 (`out/handling/pairs.py`, now `handling_dsf.PAIRS`).

The pairs settle units. The DSF data was clearly built from real-world specs
of the same kind Forza uses. The 370Z's first two relative gear ratios
(0.264, 0.430) match the Forza gearbox exactly. So do the full gearboxes of
the 1969 Camaro, Chevelle, GTO Judge and Cobra. p361 matches
`1 / (final drive * 1:1 gear)` exactly on the Viper, CTS-V, Taurus SHO,
Gallardo and GT-R. p524 matches the Forza torque peak position exactly on 10
of 45 cars.

### Mass, inertia, geometry

| ID | Meaning | Unit | Evidence |
| ---: | --- | --- | --- |
| 0 | mass | kg | Printer "mass"; data: r = 0.99 with Lua weight, median error vs Forza 3% |
| 15, 16, 17 | inertia diagonal (x pitch, y yaw, z roll) | kg m² | `FUN_008B14F0` builds a vec from them, scaled by p26. Data: 2.30, 2.36 and 2.70 times the box inertia of Forza's `BlockDim` (interquartile ranges within ±10%) |
| 26 | inertia scale | x | `FUN_008B14F0` |
| 30, 32 | CoG y and z in model space | m | `FUN_008902C0` stores (0, -p30, -p32) at spec+0x35F0 and `FUN_0088E310` adds it to every hierarchy position. Data: p32 implies 0.53 median front weight, below 0.5 on the mid-engined cars. p30 sits a median 0.24 m above the hubs |
| 599 | equals p30 on most vehicles | m | data |
| 392 | wheelbase | m | data: equals the UPVH hub wheelbase on 140 of 140 four-wheel vehicles. Read by `FUN_008BF7B0` |
| 140, 141 | gravity, gravity in another state | m/s² | `FUN_0088D750` computes static sag as `-p140 * p0 / (25 * p1)`. Default -17 and no vanilla car overrides it |

### Engine and gearbox (`FUN_008C2420` copies them, `FUN_008C3CF0` runs them)

| ID | Meaning | Unit | Evidence |
| ---: | --- | --- | --- |
| 18 | peak engine torque | game Nm | Drive torque is `p18 * curve * throttle * 0.25`. Data: p18 ≈ 14.7 × Nm^0.621 (median ratio to real torque 1.38, IQR 1.22 to 1.56) |
| 40 | idle rpm, curve start, downshift point | rpm | Downshifts below it; 650 on most cars |
| 42 | redline, curve end | rpm | Upshift threshold base. Data: equals Forza `RedlineRPM` on half the pairs, median error 1.7% |
| 522, 524, 523 | torque curve | x peak | Piecewise linear over `x = (rpm - p40) / (p42 - p40)`: p522 at x = 0, 1.0 at x = p524, p523 at x = 1 |
| 183, 184, 185, 186 | shift thresholds | x p42 | Auto upshift when rpm > p183 * p42. The others are copied but their use isn't traced |
| 275 | reverse | x reference | Forced negative (a positive value becomes -0.25 x) |
| 276..281 | gears 1 to 6 | x reference | Speed per rpm relative to the reference gear. Only six slots exist |
| 282 | forward gear count | int (stored as float) | Index of top gear |
| 360 | driven wheel radius | m | Data: Forza tyre radius, median error 2% |
| 361 | overall ratio | 1 / ratio | Data: `1 / (final drive * reference gear)`, where the reference is the Forza gear nearest 1:1 |
| 160 | top speed limit | mph | Printer "limit topSpeed". Data: vanilla top gear at redline equals p160 (ratio median 1.01, min 0.99) |
| 187 | reverse speed limit | | `FUN_008B2DF0` multiplies by 0.6705 |
| 355, 356 | engine and driveline inertia | game | Integrated as `dt / p355`, `dt / p356`; at the wheels a reflected mass `25 (p355 / g^2 + p356) / (p361^2 p360 pi/30)` kg ("Drive force, drag and coasting") |
| 357, 358, 359 | engine friction | game | `((p359 * \|w\| + p358) * w + p357) * dt` |
| 364 | rev limit band | x | gearbox E[0x15] |
| 516 | shift time | s | Stored as `p516 * 25` frames |
| 569, 570 | clutch stiffness, clutch torque limit | | Limit is `p570 * p18 * 0.25` |
| 371 | front drive share | 0..1 | `FUN_008B2DF0`: front gets p371, the rear axles share the rest. Data: 1 on every FWD car, 0.15 to 0.3 on AWD, absent on RWD |

### Resistance

| ID | Meaning | Evidence |
| ---: | --- | --- |
| 13 | linear rolling resistance | `FUN_008BA760`: `0.25 x p13 x v` per car (shared over the wheels), x 25 N (impulse units, "Drive force, drag and coasting"); also in the shift logic's predicted acceleration (`FUN_008BEE70`) |
| 509 | aerodynamic drag | `FUN_008BE410`: `p509 x v^2` x the governor factor, x 25 N. DSF's values are 0.8 to 2 times what Forza's drag would give (#516) |

### Suspension (`FUN_008BA900`, `FUN_0088D620`)

| ID | Meaning | Evidence |
| ---: | --- | --- |
| 1 | spring rate | Force = p1 x compression, times p505 on one axle, times `1 + p507 * compression / p3` |
| 2 | damper rate | Times p506 on one axle. Times p508 when extending |
| 3, 4 | travel and lower clamp | Compression is clamped to [p4, p3] and the force ramps 5x beyond p3 |
| 25, 188, 292, 469 | ride offset and droop clamps | `FUN_0088D620` |
| 505, 506, 507, 508 | axle scales, progression, rebound | as above |

Data: p1 and p2 run a median 1.4 and 1.7 per kg of mass. Their interquartile ranges span 43% and 49% of the median.

### Tyres (`FUN_008B8110`, `FUN_008B9900`, `FUN_008B2DF0`)

| ID | Meaning | Evidence |
| ---: | --- | --- |
| 367, 369 | lateral and longitudinal slip stiffness | `FUN_008B8110`: the slip angle's force takes p367 (x p517 on the rear), the slip ratio's `4 x p369` ("Drive force, drag and coasting"; `formats/vo3d.py` names them so since #517: `tyre_lat_stiffness`, `tyre_long_stiffness`) |
| 368 | grip, the force limit scaled by load | Data: 0.65 x mass, interquartile range 0.60 to 0.67. The designers set grip from mass |
| 376, 377, 378 | friction falloff | `mu = p376 * p378 / (p376 + slip speed) + p377` |
| 517 | lateral stiffness scale on the rear axle | `FUN_008B8110`: multiplies p367 on the wheels with `+0x15C` = 0 |
| 529, 530, 531 | same falloff when the handbrake is on | |
| 525 | surface grip sensitivity | `FUN_008B8110`: the force limit is scaled by `1 + (mu_surface - 1) * p525` (clamped 0..2), mu from the surface table (below). Default 1; 1.2 to 1.5 on five supercars (they lose more off road) |
| 526 | drive feedback on soft ground | on a soft surface (table +0x10 = 1) the wheel's drive-reaction term (wheel +0x148, summed over the wheels by `FUN_008BD170`) is scaled by `soft * p526 + (1 - soft)`. Default 1; 1.2 on the off-road, SUV and pickup cars. 0 leaves the driven wheels spinning without traction (section "Off road") |
| 519, 520, 521 | soft-ground digging force | only on soft surfaces and if p519 > 0: a force of `(p519/p521 - p519/(p521 + slip speed))` along the slip, p520 another scale. Defaults 0, 0.5, 8; 50 to 120, 0.25, 1 on the off-road cars, SUVs and pickups |
| 413, 414, 514, 515 | camber limit, combined-slip shaping | read in `FUN_008B8110`, not decoded |

### Driver aids, steering, cameras

| IDs | Group | Reader |
| --- | --- | --- |
| 24, 166, 239, 365, 366, 393 | launch and burnout assist. p239 enables it, p166 is the throttle threshold, p24 the speed limit, p365 a ramp | `FUN_008BCBB0` |
| 298 | max steering angle, degrees: the front wheels' lock at any speed; the ports take Forza's ("Steering lock") | `FUN_008B2DF0`, `FUN_008AF860`, `FUN_008AF790`, `FUN_008BD9B0` |
| 379..391, 470, 494, 495 | steering response. Values lerp by yaw rate x p391 and fade with speed between p383 and p384 | `FUN_008AF860` |
| 344..354, 372..375, 411, 412, 496, 510, 511 | stability or aligning-torque assist (speed², steering and slip terms) | `FUN_008BD9B0` |
| 300..305, 327..329, 337..342, 394..396, 535..537, 549..554 | camera mounts, a vec3 per camera index 0x10..0x1C. Measured in game: 535..537 the Bonnet camera, 327..329 the Bumper camera, 300..302 the chase camera (`research/cockpit.md`, "Cameras") | `FUN_0088DF80`, `FUN_0088E230` |
| 430, 431, 432 | camera 0x14 offset from hierarchy marker 0x2F | `FUN_0088DF80` |
| 571..582 | dangling wing-mirror pendulum clamp limits and rest arm offsets (role 40 left, role 41 right; "Blind VO3D parameters decoded") | `FUN_00874B00`, `FUN_0086DF80`, `FUN_0086E2A0` |
| 585..595 | visual wheel kingpin/caster (`585..587`), front/rear camber (`588..593`, `<0` solid axle), tyre smoke bool (`594`), wheel lateral flex (`595`) | `FUN_0088F630`, `FUN_00873B00`, `FUN_00874700`, `FUN_00877720` |
| 605, 606 | speedometer range in mph (`research/cockpit.md`), read with p40 and p42 by the gauge code, not audio | `FUN_00891670` |
| 596, 597 | engine audio: the rpm sent to Wwise is rpm + p596 x (rpm^2/p42 - rpm); p597 scales throttle under wheel slip (`research/engine-sound.md`) | `FUN_008B2370` |

The appendix lists every ID with vanilla statistics, the default and the
functions that read it. The ~40 vanilla IDs that had no reader inside the
vehicle-code range `0x0086xxxx..0x008Fxxxx` have now been traced across the
whole executable ("Blind VO3D parameters decoded"): 22 are camera parameters
in `0x005Bxxxx`/`0x005Cxxxx`/`0x007Exxxx`, two (`p538`, `p559`) are cockpit
hand anchors (`FUN_005743E0`, `research/cockpit.md`), `p595` is read in
`FUN_00873B00`, and four (`p310`, `p313`, `p410`, `p513`) are statically
unread outside debug `$VEdit$GETP`.

## Forza side

`src/dsfforza/build/handling.py` reads the vanilla configuration of a car from
`media/db/gamedb.slt`, FH1 first and then FM4 (extract with
`dsff xiso extract <iso> media/db/gamedb.slt out/db/fh1_gamedb.slt`).
Joins and units, checked on the 370Z:

| Value | Source |
| --- | --- |
| mass, CoG height, front weight, inertia box | `List_UpgradeCarBodyWeight` (vanilla row of the car's `CarBodyID`): `Mass` kg, `CMHeight`, `CMBackFront`, `BlockDimX/Y/Z` m. `Data_Car.CurbWeight` is in units of 100 kg |
| wheelbase, track, bounding box | `Data_CarBody` (same values as `MAXData.xml`) |
| tyre radius | `Data_Car` widths, aspect ratios and rim inches |
| drive type | `List_UpgradeDrivetrain` → `Data_Drivetrain.DrivetypeID` (1 FWD, 2 RWD, 3 AWD); AWD split from `List_UpgradeDrivetrainDifferential.RearToqueSplit` |
| gearbox | `List_UpgradeDrivetrainTransmission`: `GearRatio0` is reverse, `NumGears` counts it, -1 marks unused slots |
| torque curve | `List_UpgradeEngine` → `List_UpgradeEngineCamshaft` (`RedlineRPM`, `TorqueCurveMaxRPM`) → `List_TorqueCurve`: samples evenly spaced from 0 rpm, in units of `TorqueScale` Nm. The last sample is a large negative value, which the tool drops |
| reference figures | `Data_Car.SimPeakTorque` (100 Nm), `SimPeakPower` (100 W), `Sim*AngVel` (rad/s), `SimTopSpeed` (m/s), `TopSpeed-mph` |

Vanilla turbos and other parts rescale the torque curve. Rather than model
each part, the tool scales the curve so its peak equals `SimPeakTorque`.
`physicsdefinition.bin` and `MAXData.xml` aren't needed.

## Top speed, gearing, engine and drag (2026-11-05, #462)

Issue #462: fast ports are slow (the Veyron "can't pass 200 mph") and the rules for
top speed, torque and drag were fits. What DSF does with them, and what the ports take.

### What the engine does (confirmed-static)

- **p160 is a governor:** `FUN_008BC4D0` (called from `FUN_008C0DF0`) divides body speed by
  `p160 * 0.447` m/s: above `0.9` (`0x00F3F318`) it fades throttle (`FUN_00562CD0`, exponent
  `4` at `0x00DD6878`), above `1` it cuts throttle and pushes back. Also read by assists
  (`FUN_008BD9B0`), audio (`FUN_00553AF0`, `0x6114A57A`), and Lua/AI getters (`FUN_008700F0`,
  `FUN_008CFAD0`). `160` is only `FUN_0088AC20`'s default (not an engine cap; old
  `TOP_SPEED_CAP` caused `#462`).
- **Gearbox & torque (`FUN_008C2420`, `FUN_008C3CF0`, `dt = 0.04 s`):** `E[3] = (int)p282`
  forward gears (`p276..p281`, max 6; reverse `p275`); speed `rel * p361 * p360 * rpm * pi/30`
  (`FUN_008C28A0`); upshift `rpm > p183 * p42`, downshift `< p40`. Torque
  `0.25 * p18 * curve * throttle * k - ((p359*|rpm| + p358)*rpm + p357) * k` (tweak product
  `k` from `FUN_008BEE70`: `+0x90`, `*param_3`, `param_3[0x31]`, `0.8` in one state; rev
  band fades torque to 0 across `p42..p42*(1+p364)`). Engine integrates `0.04/p355`,
  driveline `0.04/p356`, coupled by clutch `p569` (limit `p570 * p18 * 0.25`).
- **Power-conserving driveline & inertia:** driveline load is `p361 * (+0xD30)` (`FUN_008BEE70`);
  driven wheel speed (`+0x128`) comes from `FUN_008B9830` / `FUN_008C2880` (`E[0x27] * p361
  * p360 * pi/30`), producing tyre force (`FUN_008B9900`) of `25 * Te / (rel * p361)` N less
  friction, rotating inertia and one-step lag. `FUN_008B14F0` passes `p15..p17` (`+0x2CAC..`)
  directly as kg m² (case 2 scales `p16` by `sqrt(tweak)`).

### Speed shown and world speed (confirmed-static, checked on Reflections' data)

`FUN_008994F0` maps world speed `v` (m/s) to displayed speed: `v` up to `22` m/s
(`0x00DD9630`), above that `v * (1 + ((v - 22) * 0.00995)^1.7)` (`0x00E39F38`, `0x00E2E110`),
capped at `1.3 * v` (`0x00DD6A28`, reached at 71.5 m/s = 160 world mph -> 208 shown). Callers:
HUD (`FUN_006C5A80`, `x 2.23694` mph / `x 3.6` km/h, `0x00E18804`, `0x00E18800`), speedometer
(`FUN_00891670` via `FUN_008D6A70` / `FUN_008D5030`), and Lua `displayedTopSpeed`
(`FUN_00654130`, passed `p160` in mph).

Reflections authored gearboxes in world speed: per-gear redline ratios against Forza equal
`world_speed(v) / v` within `0.02` on 8C, CTS-V, Viper ACR, Taurus SHO, Miura and GT-R
(`uv run dsff handling_dsf gears`), and `p160` displays as the real top speed. Rules (`#462`):
**p160** = `world_speed(TopSpeed-mph)` (`handling.dsf_top_speed`: Veyron 160 -> 206 world /
268 shown); **gearbox** (rule GF, `handling.dsf_gearbox`) = Forza gear count (max 6), ratios,
reverse, `p361 = 1 / (final_drive * gear_near_1)`, each `rel` scaled by `world_speed(v_i)/v_i`;
**p516** = `GearShiftTime` (s).

### In game: before and after (confirmed-runtime)

Six ports + vanilla 214 (`Up:30,Down:6`, world mph; `p160` read back via `topSpeed`):

| Car (host) | p160 before / after (shown) | 0-60 s | 0-100 s | top in 30 s, mph | accel at end, m/s^2 (after) |
| --- | --- | --- | --- | --- | --- |
| 1 Veyron 16.4 SS (214) | 160 (208) / 206.2 (268) | 2.45 / 2.55 | 5.25 / 5.47 | 160.0 / 185.7 | 0.14 |
| 2 Venom GT (225) | 160 (208) / 210.0 (273) | 2.12 / 2.20 | 4.76 / 4.02 | 160.0 / 194.8 | 0.11 |
| 3 LFA (182) | 147.7 (184) / 157.5 (203) | 2.60 / 2.58 | 6.40 / 6.22 | 147.7 / 157.2 | at p160 |
| 4 M5 2012 (147) | 148.5 (186) / 158.4 (205) | 3.43 / 3.22 | 7.78 / 7.59 | 146.8 / 153.0 | 0.31 |
| 5 Sagaris (227) | 142.4 (174) / 151.9 (192) | 2.78 / 2.82 | 6.78 / 6.54 | 142.4 / 150.1 | at p160 |
| 6 Liana (179) | 102.0 (111) / 99.5 (107) | 9.19 / 9.50 | - | 98.1 / 97.4 | at p160 |
| vanilla 214 LP670-4 SV | 160 (208) | 2.44 / 2.51 | 6.03 / 6.11 | 160.1 / 160.1 | |

LFA, Sagaris and Liana settle at their Forza-displayed `p160`; Veyron and Venom pass 185 and
195 world mph within 2 km and remain accelerating (launches within 4% of before).

### Drive force, drag and coasting

Decoded whole and verified against dyno runs (`#516`; `src/dsfforza/build/handling_sim.py`).

**Physics step (confirmed-static, `FUN_008C0DF0`):** (1) wheel ground speeds -> `+0x128`;
(2) `FUN_008BBE30` sets boost `controls[0x31]` (`+0xC4`), `FUN_008BC4D0` sets governor
`controls[0]` (`1 - ((x-0.9)/0.1)^4 * throttle` past `0.9*p160`), `FUN_008BD9B0` sets axle/side
scales `+0xB4..+0xC0`; (3) `FUN_008BEE70` calls `FUN_008C3CF0` with throttle `controls[0x36]`,
`k = (0.8 if +0xD84 > 0.9 else 1) * engineTweak(+0x90) * controls[0] * controls[0x31]`, and
previous-step driven tyre load `+0xD30`; (4) driven wheel speeds (`+0x134`) receive
`p371` front / `1-p371` rear of driveline lead (scaled by `p497`); (5) `FUN_008BD170` runs
tyres (`FUN_008B8110`), rolling resistance (`FUN_008BA760`) and suspension, accumulates forces
(`FUN_008C18F0`), stores new `+0xD30`; `FUN_008C0C50` adds drag (`FUN_008BE410`).

**Implicit engine/driveline solve (`FUN_008C3CF0`):** `Ie dw/dt = Te - g tc` and
`Id dd/dt = tc - Kt(d - s) - 0.002 k d`, where `Ie = p355`, `Id = p356`, `0.002 = E[0x19]`
(`0x00DE5850`), `d` is driveline speed (`d * p361 * p360 * pi/30`, `FUN_008C2880`),
`tc = clamp(p569*(w - d/g), +-p570*p18*0.25*eng)`, and `Kt = p361 * load / (d - s)` is
linearised on the previous step's slip.

**Tyre force (`FUN_008B8110`), resistances & unit:** slip ratio filters into `+0x13C`
(`f = min((50|slip|+1)*max(0.04|v|, 0.1), 1)`); longitudinal force is `+0x13C * 4*p369 * 10
* local_1c * mu`, lateral takes slip angle (`+0x130`) * `p367` (`* p517` rear) — confirming
**`p369` is longitudinal and `p367` is lateral** (`#517`). Straight-ahead `local_1c` uses
`balance = p345 + p511*(v/1000)^2` and `level = 1 + p510*(v/1000)^2` (`0x00DD6EA8` = 0.001).
Rolling resistance (`FUN_008BA760`): `0.25 * p13 * v * min(|v|,1) * controls[0]` (surface
factor 1 across `0x00E3755C`; also enters `FUN_008C2F00` shift prediction via `FUN_008BEE70`).
Drag (`FUN_008BE410`): `(p509 + 0.6*extra) * controls[0] * v^2` (`extra` on surface `0x38`).
**Unit:** accumulated forces are impulses per `0.04 s` step (`FUN_008BCAF0` adds `m*p140*0.04`;
`FUN_0088D9A0` integrates `dv = 25*(2F - 0.25*p13*|v| - p509*v^2)/m * 0.04`; thunk `FUN_008C4840`),
so **1 accumulator unit = 25 N**. Steady wheel force is `25*(Te/g - 0.002*d)/p361` N minus
rotating inertia `25*(Ie/g^2 + Id)*dd/dt/p361` and the one-step load lag (explaining why
earlier apparent drive factors varied per car/gear).

**Check against dyno runs (confirmed-runtime, measured / predicted accel, gears 3+):**

| Car | Vanilla, gear 3 / 4 / 5 / 6 | p13, p509 zeroed |
| --- | --- | --- |
| 214 LP670-4 SV (AWD) | 0.99 / 0.97 / 0.96 | 0.99 / 0.95 / 0.94 |
| 227 370Z (RWD) | 0.99 / 0.97 / 0.96 | 0.99 / 0.96 / 0.95 / 0.95 |
| 228 GT-R (AWD, p509 only) | 1.03 / 0.99 / 0.98 / 0.97 | 1.03 / 0.99 / 0.98 / 0.98 |
| 251 F-150 (AWD, unchanged) | 0.99 | 0.99 / 1.02 |
| 257 Beetle (RWD, p13 only) | 1.15 | 1.18 / 1.04 |

Coasting matches within 5% when `p13=p509=0` (214: 1.47 vs 1.57 m/s²) and 5.9 vs 6.4 m/s²
with them (lag ringing + 25 N rolling/drag). Unmodelled: tyre grip limit, launch assist
(`FUN_008BCBB0`), shift torque test (`FUN_008C2F00`), lateral dynamics.

### Forza-derived parameters against DSF's own cars

Issue `#516`: for each Forza value a port could take, does it bring the port closer to
DSF's own version of the same car (Reflections' tuning) or further away? The 48
vanilla/Forza pairs (`handling_dsf.PAIRS`) are tested leave-one-out (best host other than
its own model) in three variants:

- (a) today's rules (`handling_dsf.build`, feel medoid, no `handling_tune`);
- (b) (a) plus one Forza-derived value at a time, each through the decoded units:
  - torque: p18 and the knots p522..p524 so that DSF's steady wheel force equals Forza's
    torque x overall ratio / tyre radius at every rpm,
    `p18 x curve(rpm) = 4 x (T(rpm) / (25 r) + friction(rpm))`;
  - inertia: `p355 = (Data_Engine.MomentInertia + flywheel) x pi / (750 r)` (the reflected
    inertia `25 Ie / (g^2 p361^2 r pi/30)` equal to the real `I / (g^2 p361^2 r^2)`);
  - drag: `p509 = drag x GameDragScale x 0.002226 / 25`. The 0.002226 reads Forza's column
    as 1e-4 lbf per mph^2 (in N per (m/s)^2). That is a hypothesis, not decoded from Forza:
    it gives the LP670 a CdA of 0.69 m^2, and aero power at Forza's own `SimTopSpeed` is 76%
    of `SimPeakPower` (median of 678 cars, IQR 68..84%);
  - split: `p371 = 1 - RearToqueSplit` (AWD);
  - cog: p30 without the 0.052 m offset of rule CY;
  - box: p15..p17 the box inertia of `BlockDim`, without the 2.30 / 2.36 / 2.70;
- (c) all of them together.

Behaviour is the model's prediction from a rolling 60 mph start: time to 100 and 150 mph,
speed after 20 and 60 s. Run with `uv run dsff handling_sim pairs --csv out/h516/pairs.csv`.
Median error against DSF's car over the pairs (parameters: |log ratio| for p18, p355, p509,
p15..17, |difference| for the rest; times |log ratio|; speeds mph), and on how many pairs
the variant beats (a) / loses to it by more than 1%:

| Variant | p18 | p522 / 523 / 524 | p355 | p509 | p371 (AWD) | p30 m | p15 / 16 / 17 | 60-100 | 60-150 | v after 20 s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (a) today | 0.057 | 0.05 / 0.05 / 0.10 | 0.21 | 0.56 | 0 | 0.025 | 0.065 / 0.048 / 0.094 | 0.135 | 0.159 | 4.8 |
| torque | 0.60 (0 / 48) | 0.16 / 0.29 / 0.28 (10, 1, 2 better) | | | | | | 0.80 (2 / 40) | 1.03 | 28.3 (3 / 45) |
| inertia | | | 0.74 (8 / 40) | | | | | 0.148 (23 / 23) | 0.161 | 4.8 (18 / 10) |
| drag | | | | 0.59 (21 / 15) | | | | 0.140 (17 / 21) | 0.229 (3 / 8) | 6.3 (17 / 28) |
| split | | | | | 0 (3 / 11 of 14) | | | 0.135 (5 / 4) | | 4.8 |
| cog | | | | | | 0.050 (11 / 37) | | | | |
| box | | | | | | | 0.83 / 0.86 / 0.99 (1 / 47) | | | |
| (c) all | 0.60 | 0.16 / 0.29 / 0.28 | 0.74 | 0.59 | 0 | 0.050 | 0.83 / 0.86 / 0.99 | 0.71 (2 / 37) | 1.11 | 25.9 (3 / 45) |
| pace (below) | 0.109 (10 / 35) | | | | | | | 0.150 (21 / 23) | 0.30 (2 / 9) | 5.9 (18 / 26) |

(a)'s p18, p30 and p15..p17 errors are in-sample: rules TP, CY's offset and the inertia
multipliers were fitted on these pairs (TP's leave-one-out error is 0.060, "Leave-one-out
check" below; the offset's and the multipliers' held-out errors are in "Held-out validation
of the handling fits"). The derived values miss DSF's by much more than that.

What DSF's values are to the Forza-derived ones (DSF / derived, median and IQR over the pairs):

| Parameter | Median | IQR | IQR / median |
| --- | --- | --- | --- |
| p18 | 1.82 | 1.57..2.02 | 0.25 |
| p355 | 2.10 | 1.53..2.85 | 0.62 |
| p509 | 1.48 | 0.83..2.00 | 0.79 (39 pairs with drag) |
| p15 / p16 / p17 | 2.30 / 2.35 / 2.70 | ±6 to ±13% | 0.12 / 0.10 / 0.19 |

DSF's cars are not Forza's physics in DSF's units. Their engines are about 1.8 times
stronger, and they push against resistances far above real ones: `p13 = 10` is
`25 x 2.5 x 40` = 2500 N of rolling resistance at 40 m/s, where a real car has about 200. In
60 to 100 mph a vanilla car accelerates much like Forza's (the model's 60-100 time over
Forza's `SimTimeTo100MPH - SimTimeTo60MPH`: median 1.06, IQR 0.93..1.29, 46 pairs). Grip
is about twice Forza's (cornering in the stock dyno 2.13 x Forza's `SimLatGees60MPH`, 6
cars; braking 1.8 to 2.1 g against Forza's 0.83 to 0.97 from `SimBrakeDistance60MPH`).
DSF's gravity is 17 m/s^2 (p140), 1.73 x real, but the engines don't follow it: the torque
ratio spreads 25% per car, and the cars' straight-line pace is Forza's, not 1.73 x.

So taking DSF-unit values from Forza moves every port away from DSF's car: torque by a
factor of about 1.8 on all 48 pairs (2.2 x slower 60 to 100 mph), engine inertia and box
inertia on 40 and 47, drag mixed on the value and worse in behaviour, the AWD split on 11
of 14, the CoG offset on 37. The fits stay. What is derived and holds is the maths: the
model predicts a port's straight-line behaviour from its VO3D.

One Forza-derived rule that does target DSF's behaviour: "pace", p18 set so DSF's model runs
60 to 100 mph in Forza's own time (Forza's figure through DSF's maths, as p160 takes
Forza's top speed). It can only match DSF's car as closely as vanilla matches Forza (the
1.06 ratio above, IQR 0.93..1.29), and over the pairs it doesn't beat TP: p18 error 0.109
against 0.057 (10 pairs better, 35 worse; TP's leave-one-out error is 0.060), 60-100 error
0.150 against 0.135 (21 better, 23 worse), 60-150 0.30 against 0.16.

**In game (confirmed-runtime).** Seven pairs, each as the vanilla car and on the variants'
handling over the vanilla body (`uv run dsff handling_sim archive out/h516/var-<v>.sp --ids
... --variant <v>`: the variant's handling values over the car's own VO3D, cameras kept).
One `run-series.ps1 -Vm -Dyno` call, keys `Up:25,Down:6; Up:12,None:14,Down:6`; runs
vm1-20261105-231123 (vanilla), -232244 (a), -233342 (c), -234411 (pace). The model's
60-100 mph times were written down before the run (`handling_sim predict`,
`out/h516/predict.txt`):

| Car | 0-60 s: vanilla / a / c / pace | 60-100 s measured: vanilla / a / c / pace | measured / predicted |
| --- | --- | --- | --- |
| 214 LP670-4 SV (AWD) | 2.42 / 3.36 / 7.94 / 5.08 | 3.60 / 3.40 / 6.95 / 4.08 | 1.03 / 1.10 / 1.09 / 1.11 |
| 228 GT-R (AWD) | 4.21 / 3.40 / 8.63 / 3.31 | 4.44 / 4.44 / 9.72 / 4.32 | 1.07 / 1.06 / 1.11 / 1.05 |
| 227 370Z (RWD) | 3.30 / 3.38 / 11.48 / 3.54 | 5.68 / 6.28 / - / 7.04 | 1.08 / 1.08 / - / 1.09 |
| 182 Viper ACR (RWD) | 2.62 / 2.94 / 8.42 / 2.86 | 4.99 / 5.48 / 9.24 / 4.16 | 1.00 / 0.96 / 1.05 / 0.92 |
| 147 CTS-V (RWD) | 3.58 / 4.15 / 8.64 / 3.46 | 6.37 / 8.15 / 12.32 / 5.76 | 0.95 / 1.08 / 1.10 / 1.09 |
| 128 MiTo (FWD) | 4.51 / 5.55 / 21.73 / 5.82 | 9.29 / 13.24 / - / 14.28 | 1.04 / 1.11 / - / 1.12 |
| 275 Scirocco R (FWD) | 3.66 / 5.50 / 9.59 / 4.86 | 5.51 / 10.72 / - / 7.81 | 1.01 / 1.04 / - / 1.07 |

("-": 100 mph not reached in 25 s.) The model holds on ports' handling too: 0.92 to 1.12,
leaning 6% optimistic. (c) puts every car 2 to 5 times slower to 60 than DSF's own. The
FWD pairs are slow on today's rules as well: on the Scirocco the engine friction rule (p358
= the drivetrain donor's x the p18 ratio, 0.0100 against vanilla's 0.006) alone takes the
model's 60-100 from 6.4 to 10.3 s; the MiTo's gap is spread over its redline, p361, drag and
p13.

### Audit: where every handling rule comes from

Every rule, constant, curve, clamp, scale and ranking in `handling.py`, `handling_dsf.py`,
`handling_tune.py` and the stat bars, as on master before #462 (8200cfa). Class:
**derived** (a Forza or DSF field, engine code, a vanilla measurement, a physical
definition), **fitted** (chosen so the output looks right, matched to vanilla's
distribution, or a per-car exception), **unknown**. A fit stays until a derived rule,
verified in game against vanilla behaviour, replaces it; it carries `TODO(fit, #N)` in the
code, the issue saying what its derivation needs.

| # | Rule (code) | Params | Source | Class | Now |
| ---: | --- | --- | --- | --- | --- |
| 1 | VO3D layout, `EXE_DEFAULTS` | all | `FUN_0088BD60`, `FUN_0088AC20` | derived | kept |
| 2 | start from the host's VO3D (rule H) | all not below | DSF's own tuning of a similar car (vanilla is the target for behaviour) | derived | kept |
| 3 | mass | 0 | `List_UpgradeCarBodyWeight.Mass` | derived | kept |
| 4 | inertia = 2.30 / 2.36 / 2.70 x box inertia of `BlockDim` | 15..17 | median ratio over the 48 pairs | fitted | validated held out (authored domain; "Held-out validation of the handling fits"), #518 |
| 5 | top speed = 50.83 + 0.477 x `TopSpeed-mph`, capped at 160 | 160 | fit over the pairs; the cap has no source | fitted | **derived**: the world speed DSF shows as `TopSpeed-mph` (`FUN_008994F0`) |
| 6 | redline | 42 | `RedlineRPM` | derived | kept |
| 7 | tyre radius (AWD: split-weighted) | 360 | `Data_Car` tyre sizes | derived | kept |
| 8 | steering lock | 298 | `SteerMaxAngle` | derived | kept |
| 9 | peak torque TP = exp(3.235) Nm^0.121 kW^0.450 | 18 | fit over 45 pairs | fitted | validated held out ("Held-out validation of the handling fits"), #516 |
| 10 | torque curve shape | 522..524 | whole `torque_curve` feel medoid (5h/20y; keeps host on same-model / family) | fitted (medoid) | **updated H -> medoid** (cuts MAD on all three knots: 0.540->0.474, 0.893->0.785, 1.031->0.871), #462 |
| 11 | gearing GX: host's gear count and spacing, top gear at the host's multiple of p160 clamped to 1.00..1.07, first gear Forza's | 275..282, 361 | fleet IQR; the host's count | fitted | **derived** (GF): Forza's gearbox, each gear's redline speed the world speed DSF shows as Forza's |
| 12 | six forward gears at most | 282 | `FUN_008C2420` copies p276..p281 | derived | kept; a 7- or 8-speed box keeps gears 1..5 and its top gear |
| 13 | shift time A: fleet regression | 516 | ridge fit on vehicleStats specs | fitted | **derived**: `GearShiftTime` (s; p516 x 25 steps of 0.04 s) |
| 14 | rolling resistance F, longitudinal stiffness F (fleet regression, +-0.5 `F_LIMIT`) | 13, 369 | ridge fit | fitted | validated held out (`F_LIMIT = 0.5` in 48/48 folds, verified in game), #517 |
| 15 | p366, lateral stiffness A | 366, 367 | ridge fit prediction | fitted | validated held out, #517 |
| 16 | aerodynamic drag | 509 | 3-host median (`DRAG_DONOR_COUNT = 3`, keeps host on same-model / family); replaced M -> H -> N3 | fitted (median) | **updated H -> 3-host median** (MAD 0.671 vs 0.792 H / 0.851 M; filters high-drag host outliers), #462 |
| 17 | springs/dampers A, grip M | 1, 2, 368 | ridge fit prediction (1, 2; 48/48 folds); mass ratio (368; 44/48 M + 4/48 identical Z) | fitted (1, 2) / derived (368) | validated held out (static sag max 0.62 vs 0.75 of travel across 720 cars), #522 |
| 18 | CoG height CY = hub + `CMHeight` - tyre radius + 0.052 | 30, 599 | the 0.052 m offset fitted on the pairs | fitted (offset) | validated held out (authored domain), #520; static round 2026-11-12: no static reference explains it, "CoG height offset: static round" |
| 19 | CoG fore/aft CZ from `CMBackFront` | 32 | static moments | derived | kept (its clamp is row 20) |
| 20 | front weight clamped to 0.42..0.58 | 32, 345, 505 | vanilla 5..95% range | fitted | validated held out, #519 |
| 21 | axle balance W = 0.9448 - 0.8298 fw; spring scale 3.035 - 3.812 fw | 345, 505 | regressions over the fleet | fitted | validated held out, #519 |
| 22 | engine inertia A = fleet regression prediction (replaced rule R) | 355 | ridge fit prediction | fitted | **replaced R -> A** (MAD 0.684 vs 0.845 R / 0.747 H, verified in game), #516 |
| 23 | engine friction = multi-gear fleet log-linear fit on `(p18, p42, p0, p523, power_kW)` | 358 | ridge fit (`1e-3`) matching `FUN_008C3CF0`'s `p18*p523/p42` scaling | fitted | **validated held out** (MAD 1.305 / 1.120 vs 1.495 / 1.314 `donor x p18` and 1.354 / 1.170 medoid; eliminates all 62 roster `ff > 0.38` outliers), #462/#516 |
| 24 | AWD split: donor's, else 0.25 | 371 | AWD fleet median | fitted | validated held out (0.25 in 48/48 folds, reached by no port), #522 |
| 25 | feel sets from the medoid of `FEEL_DONOR_COUNT = 5` hosts of the car's drivetrain within `FEEL_YEAR_WINDOW = 20` years | steering, assists, tyre falloff, suspension geometry, engine dynamics | whole DSF sets (derived); counts from nested LOO | fitted (counts) | **updated 3h/10y -> 5h/20y** (5 hosts in 48/48 folds, 20y modal 30/48; 0.470 vs 0.525; verified in game), #522 |
| 26 | drivetrain set from the best-ranked host with the car's drivetrain | 371, 497, 517, 519..521, 525, 526, 529..531, launch block | fleet survey: these differ by drivetrain | derived | kept |
| 27 | same-model / family host keeps the host's sets | all | Reflections' own version of the car | derived | kept |
| 28 | rule choice by nested LOO (beat the host by 0.05 and 10%) over non-set `GROUPS` parameters | the `RULES` table | agreement with vanilla's values + `handling_sim` check (`p369`) | fitted (selection) | **validated & updated** (`1/2 -> A`, `509 -> H`, `538/559` moved to `NOT_HANDLING`), #522 |
| 29 | drift dial, `DRIFT_FIT` (off by default) | 369 | regression of handbrake rotation | fitted | **removed** (#517; unused dead code, behaviour regression that scored worse than off) |
| 30 | `handling_tune`: per-car p18 and p345 toward vanilla 0-60 and rotation targets; the Huayra's steering set | 18, 345, steering | closed-loop calibration | fitted (per car) | **removed** (#516; per-car calibration disallowed; Huayra steering fixed roster-wide by `EXE_DEFAULTS` + 10-year donor rule) |
| 31 | HUD stat bars: Speed, Strength, Drift regressions, clamped 0.05..1 | vehicleStats | fits over 137 vanilla cars | fitted | kept, #521 |
| 32 | `--handling forza`: `TOP_SPEED_FIT`, `CURVE_SCALE`, `CLAMP`, gear compression, `MASS_SCALED` (`TORQUE_FIT` replaced by `TORQUE_POWER_FIT`) | many | pair fits, vanilla ranges | fitted | `TORQUE_FIT` retired -> `TORQUE_POWER_FIT` (`#516`); rest kept (not the default; rule Z takes only its mass, inertia, redline, radius, lock and CoG) |

### CoG height offset: static round

Static RE round on rule CY's 0.052 m (`handling_dsf.COG_HEIGHT_OFFSET`, `#520`;
`tools/re/cog_offset.py`). Result: **ruled out statically**. No static reference in DSF
code or data accounts for the offset; p30 appears hand-entered.

**p30 rounding (static, 140 vanilla 4-wheel vehicles):** 100% are whole centimetres and
54% are multiples of 5 cm (pairs: 100% and 50%; e.g. Mito 0.30, F-350 0.40, Countach -0.25,
GT-R -0.17, Scirocco 0.20). `FUN_008902C0` stores `(0, -p30, -p32)` at `spec+0x35F0` and
`FUN_0088E310` adds it directly to every hierarchy position.

**Residual vs candidate references (48 pairs):** `p30 - (hub + CMHeight - drive tyre radius)`
has median 0.050 m, IQR 0.031..0.076, sd 0.048. A true reference would have slope ~1,
intercept ~0, and `sd(residual - x) << 0.048`:

| Candidate | Source | Median | r | Slope | sd(residual - x) |
| --- | --- | ---: | ---: | ---: | ---: |
| DSF static sag `max(p4, 17 m / (100 p1))` | `FUN_0088D750` | 0.107 | -0.13 | -0.22 | 0.059 |
| ride offset p25 | `FUN_0088D620` | 0 | -0.04 | -0.13 | 0.051 |
| dead zone p4 | `FUN_008BA900` | 0 | -0.04 | -0.07 | 0.055 |
| Forza radius - p360 | DSF drive radius | 0.004 | +0.18 | +0.66 | 0.047 |
| BlockDimY / 2 | inertia box centre | 0.429 | -0.06 | -0.05 | 0.073 |
| `PristineBoundingBoxMinY` | body lowest point | -0.333 | -0.15 | -0.32 | 0.056 |
| `ModelFront/RearStockRideHeight` | floor at ride height | 0.149 / 0.153 | -0.16 | -0.11 / -0.12 | 0.088 |
| `BottomCenterWheelbasePos` y, z | gamedb reference | 0 / -0.009 | -0.07 / -0.01 | | 0.051 / 0.103 |
| `CMHeight` itself | proportional | 0.481 | -0.32 | -0.20 | 0.103 |

None explains the residual (static sag has the wrong sign and twice the median; drawn wheels
sit within +4 mm front / -8 mm rear of the hub table on vanilla cars). Open non-static
items: (1) FM4's `CMHeight` reference (requires FM4 recompilation), and (2) DSF's physics
ground contact under rest hubs (`FUN_008BA900`, runtime check). Dropping the 0.052 m offset
would lower CoG by 5.2 cm on every non-same-model port and requires an in-game handbrake
check first. As an authored value the offset is validated held out ("Held-out validation of
the handling fits": 0.032 m mean error against 0.057 without it).

## DSF-first mapping

Default (`src/dsfforza/build/handling_dsf.py`): start from the host's complete VO3D
(`host_select.py`: same model, else same family, then engine/body/size/drivetrain/era) and
change as little as possible. Every parameter gets one of these rules:

| Rule | Value |
| --- | --- |
| H | the host's |
| M | host x (new mass / host mass) |
| F | host moved by the fleet model: a least-squares fit over the vanilla fleet (4-wheel cars with vehicleStats specs) of the parameter, in log when always positive, against log weight, log power, log torque, model year, FWD, AWD; new = host x exp(f(new specs) - f(host specs)), the log change limited to +-0.5 (`F_LIMIT`, 0.61x..1.65x; validated held out, #517; was +-22%) |
| A | the fleet model's own prediction for the car's specs |
| Z | the Forza car's values: mass, redline, tyre radius, lock, shift time; p160 the world speed shown as Forza's top speed (#462; was 50.8 + 0.477 x Forza top speed, capped at 160); inertia 2.30/2.36/2.70 x box inertia (validated held out, #518) |
| TP | peak torque p18 = exp(3.235) x Nm^0.121 x kW^0.450 (Forza curve peak torque and power, fitted on the 45 pairs without the Volt, F-350 and Q7) |
| CY | CoG height p30 = hub height + Forza CMHeight - drive tyre radius + 0.052 m |
| CZ | CoG fore/aft p32 from Forza's front weight |
| GF | gearing (#462): Forza's gearbox, each gear's redline speed the world speed DSF shows as Forza's ("Speed shown and world speed") |
| GX | (before #462, the LOO check only) gearing: the host's gear count and spacing; top gear at redline at the host's multiple of p160, kept inside the fleet's 1.00..1.07; first gear where Forza's first gear and final drive put it, the gears between on the host's log spacing |

Whole sets instead of single values (never blended parameter by parameter):

| Set | Parameters | Donor |
| --- | --- | --- |
| steering | 298, 379..391, 470 | the medoid of the host and the next four best-ranked hosts (`FEEL_DONOR_COUNT = 5`) with the car's drivetrain and within 20 model years (`FEEL_YEAR_WINDOW = 20`; validated held out, #522; was 3 hosts / 10 years) (the one closest to the others, fleet-normalised); p298 is then replaced by Forza's lock (rule Z, "Steering lock") |
| assists | 344, 351..354, 373..375, 411, 496, 510, 511 | medoid (p345 follows the weight distribution, rule W) |
| tyre falloff | 376, 377, 378 | medoid |
| suspension geometry | 3, 4, 25, 188, 292, 505..508 | medoid |
| engine dynamics | 356, 357, 359, 362, 364, 569 | medoid; then 355 (engine inertia) = fleet model prediction (rule A; validated held out, #516; was rule R) and 358 (friction) = multi-gear fleet log-linear fit on `(p18, p42, p0, p523, power_kW)` (`FleetModel.predict_p358`, validated held out, #462) |
| torque curve | 522, 523, 524 | medoid (keeps host on same-model / family; validated held out, #462) |
| drivetrain | 371 split, 497, 517, 519..521, 525, 526, 529..531 (handbrake), launch/burnout block 24, 166, 239, 365, 393 | the best-ranked host with the car's own drivetrain |

A set is copied as the donor has it: a parameter the donor leaves out (the
engine's default applies, `handling.EXE_DEFAULTS`) is left out of the port
too, or written as that default where the host sets it. Until 2026-10-24 it
was written as 0 ("Off road" below).

The drivetrain set follows the fleet: p530 (handbrake grip) is 0 on all 23
AWD and 16 FWD vanilla cars with specs and 0.15..0.5 on the RWD ones; the
combined-slip terms 519..521, 525, 526 appear together on 9 AWD cars; the
drive split p371 is 1 (FWD), 0 (RWD), 0.15..0.5 (AWD). The launch block
moved here after the FWD Mito, given a RWD donor's launch assist, lost 1.5 s
to 60 mph in game (run 20261022-083248). On a host of the car's own model
family (identity score 30 or more) the host's sets are kept; on a host of
the car's own model (identity 60, e.g. the Forza 370Z on vanilla 227) every
value is kept except the wheelbase and the CoG offset that follow the hubs,
since that VO3D is Reflections' version of the car.

Chosen rules (`RULES`): a rule other than H only where the leave-one-out
check below improves on the host's own value by at least 0.05 and 10%, or
where the in-game runs showed the host's value hurting:

| Params | Rule |
| --- | --- |
| 0 mass; 15, 16, 17 inertia; 42 redline; 160 top speed; 360 tyre radius | Z |
| 298 steering lock | Z: Forza `SteerMaxAngle`, also on a same-model host (`SAME_MODEL_RULES`; "Steering lock", #54) |
| 18 peak torque | TP |
| 30 CoG height (and 599, its copy) | CY |
| 32 CoG fore/aft | CZ |
| 1, 2 springs, dampers | A (validated held out in 48/48 folds, #522; static sag stays <= 0.62 of travel across 720 roster cars vs 0.75 under M) |
| 345 axle balance; 505 spring axle scale | W: 0.9448 - 0.8298 x fw and 3.035 - 3.812 x fw, fw the Forza front weight (clamped 0.42..0.58) |
| 355 engine inertia | A (validated held out, #516; replaces failed rule R) |
| 509 aerodynamic drag | 3-host median (`DRAG_DONOR_COUNT = 3`, keeps host on same-model / family; validated held out, #462; replaced M -> H -> N3) |
| 368 grip | M (grip in g stays the host's) |
| 13 rolling resistance; 369 longitudinal stiffness | F |
| 366; 367 lateral stiffness | A |
| 516 shift time | Z: `GearShiftTime` (#462) |
| 275..282, 361 gearing | GF (#462) |
| everything else | H, or the set donors above |

Mass, inertia, torque, redline, top speed and tyre radius replace the host's
values. They are the car's identity (how heavy, how strong, how fast), and in
the check they beat every host-relative alternative by a wide margin.

The HUD's stat bars (`vehicleStats` Speed, Strength, Drift, Reflections'
own summary of each car) are generated for ports (`stat_bars`, passed
through `ported.lua` to `register.lua`), fitted over the 137 vanilla cars that
have them: Speed = -0.6525 + 0.0101 x p160 + 0.0587 x ln(kW/kg), Strength =
-2.1427 + 0.3429 x ln(p0), Drift = 1.2138 + 0.2739 x ln(kW/kg) - 0.369 FWD
- 0.150 AWD, clamped to 0.05..1. Leave-one-out mean errors 0.042, 0.041 and
0.127 (bar spreads 0.24, 0.18, 0.28). The Speed bar is p160 (r 0.97), the
Strength bar the weight (r 0.82); the Drift bar is power-to-weight and
drivetrain, not the drift parameters, and it doesn't track the handbrake
rotation measured in game (the CTS-V and the 1969 Charger have Drift 1.0 and
rotate least; the Mito, Drift 0.26, rotates like the 370Z).

The bars are hand ratings (confirmed-static, 2026-11-14): `vehiclestats.lua`
holds them as plain numbers (146 entries), and no game code computes them. All 146
Drift values are fifteenths written to two decimals, rounded or cut (0.13, 0.2, 0.26,
0.33 ... 0.93, 1: 14 values), and so are 125 of the 146 Speed values (26 values).
Strength takes 55 values, mostly off that grid (27 on it), and follows the weight
only at r 0.82. So the bars are an authored
domain (AGENTS.md, "Authored domains"), and the regressions above, with their
leave-one-out errors, are their source.

### Leave-one-out check (offline-checked)

`uv run dsff handling_dsf loo`: for each of the 48 vanilla cars that also
exist in Forza, build its VO3D from its Forza data as if DSF didn't have it:
host = the best-ranked host that is not of its own model (the 370Z goes on
228 GT-R, the GT-R on 240 RUF CTR3, the CTS-V on 206 Jaguar XF-R ...), fleet
fits without its model, set donors without it. Compare every parameter to
Reflections' actual VO3D for that car; error = |value - actual| / fleet
spread (MAD), clipped at 10; weights 1 for the feel, engine, gearing and
body groups, 0.5 for the unread blocks. Gearing is scored on what it does:
speed at redline in first and second gear, top gear at redline / p160, gear
count.

Figures from before the 10-year donor rule (with it the default's weighted
mean is 0.638 and steering 0.492: "Rule change" below).

| Group | DSF-first (default) | DSF-first, host sets | Forza mapping | Host unchanged |
| --- | ---: | ---: | ---: | ---: |
| tyres (grip, stiffness, falloff, handbrake) | 0.457 | 0.477 | 0.544 | 0.561 |
| steering | 0.501 | 0.600 | 0.600 | 0.600 |
| assists | 0.489 | 0.516 | 0.519 | 0.519 |
| suspension | 0.894 | 1.029 | 1.029 | 1.028 |
| engine | 0.534 | 0.521 | 0.574 | 0.577 |
| gearing | 1.329 | 1.329 | 1.669 | 1.411 |
| body (mass, inertia, CoG, drag) | 0.353 | 0.353 | 0.459 | 0.648 |
| drivetrain set | 0.474 | 0.474 | 0.535 | 0.554 |
| weighted mean, all parameters | 0.647 | 0.676 | 0.727 | 0.723 |

Per car the default beats the Forza mapping on 38 of 48 (median 0.629 vs
0.696). The engine rules give up a little in this check (355 at 0.85 against
0.73 for a plain medoid) for what the game showed: launches within a few
percent of the vanilla cars (below). Selected parameters (mean error; lower is better):

| Param | Host | DSF-first | Forza mapping |
| --- | ---: | ---: | ---: |
| 0 mass | 0.55 | 0.22 | 0.22 |
| 16 yaw inertia | 0.51 | 0.17 | 0.17 |
| 18 peak torque | 0.91 | 0.63 | 0.78 |
| 30 CoG height | 0.99 | 0.18 | 0.99 |
| 160 top speed | 0.39 | 0.27 | 0.27 |
| 355 engine inertia | 0.84 | 0.85 | 0.92 |
| 367 lateral stiffness | 0.59 | 0.40 | 0.61 |
| 368 grip | 0.67 | 0.39 | 0.39 |
| 369 longitudinal stiffness | 0.52 | 0.44 | 0.57 |
| 516 shift time | 0.49 | 0.38 | 0.49 |
| 530 handbrake grip | 0.67 | 0.43 | 0.67 |
| 298 steer angle | 0.37 | 0.26 | 0.37 |
| 376 tyre slip scale | 0.69 | 0.43 | 0.69 |
| 389 steering | 0.74 | 0.66 | 0.74 |
| first-gear speed at redline | 0.92 | 0.63 | 0.63 |
| second-gear speed at redline | 0.74 | 0.65 | 0.70 |
| gear count | 0.32 | 0.32 | 0.42 |

Torque LOO `|log error|` over the pairs: torque-only `14.7 * Nm^0.621` median 0.075 (p75
0.175); torque+power (TP) 0.060 / 0.102 (`vehicleStats` fits 0.086–0.11). Remaining error is
mainly per-car hand tuning of whole steering/assist/tyre sets (kept whole, never mixed);
unread blocks (`571..598`) stay the host's.

### Held-out validation of the handling fits

Handling values are an authored domain (AGENTS.md, "Authored domains"): a rule fitted to
Reflections' cars ships once its error is measured on cars it was not fitted on. This
section is that measurement for the fits of #516 to #520 and #522
(`uv run python tools/re/handling_heldout.py [--json out.json]`; 2026-12-16, Idle priority
on one job-pool slot).

**Folds.** Leave one model out. Over the 48 vanilla/Forza pairs (`handling_dsf.PAIRS`, with
172 -> 173 for the 2009 Challenger SRT8 and 207 -> `JAG_XKRS_12` for the 2010 street XKR
instead of the 1,245 kg GT2 race car) a fold takes out the pair's vanilla model: its
host_select same-model IDs (identity >= 60) and every variant of the same vehicle (civ, cop,
taxi, drift, rally, ...). That makes four two-car groups (227/299 370Z, 175/303 Charger,
273/278 Solstice, 274/275 Scirocco; the Scirocco's civilian 274 is out of the leave-one-out
check above, which keeps it as host). No pair shares a group with another, so there are 48
folds. The model is removed from the fleet before building each context and scoring scales,
so it leaves the fitted constant, the host ranking (host = best-ranked host outside it),
the set donors, the donor-distance scales, the fleet regressions and the MAD error scales
together. Over the vanilla fleet (rule W's lines) a fold takes out one vehicle name with
its variants: 137 cars (four wheels, specs, hubs read). **Selections** (the rule table, the
feel donors, the F limit) are repeated inside each fold on the 47 other pairs (nested
leave-one-out), whose own contexts and MAD scales exclude both the outer and current models;
the held-out pair is scored on what its fold chose. Errors are as in the check above
(|value - Reflections'| / fold MAD, "MAD error"), with |log ratio| or plain units where they
say more. "Nearer" counts pairs where the rule is strictly nearer Reflections' value than
the host's.

**Inertia (#518, p15..p17 = k x Forza's box inertia).** k is the median ratio of
Reflections' value to `Mass (BlockDim_a^2 + BlockDim_b^2) / 12`; refitted per fold it moves
2.294..2.302, 2.359..2.363 and 2.698..2.700 (full sample 2.298, 2.361, 2.699; shipped
2.30, 2.36, 2.70).

| p | held out: \|log error\| median (IQR), MAD error, nearer | shipped k (in-sample) | host | host x mass (M) | box, k = 1 |
| --- | --- | --- | --- | --- | --- |
| 15 | 0.060 (0.037..0.096), 0.177, 37/48 | 0.058, 0.173 | 0.184, 0.530 | 0.114, 0.289 | 0.832, 1.167 |
| 16 | 0.043 (0.023..0.084), 0.142, 39/48 | 0.043, 0.140 | 0.180, 0.505 | 0.096, 0.252 | 0.859, 1.282 |
| 17 | 0.095 (0.054..0.144), 0.297, 30/48 | 0.094, 0.296 | 0.125, 0.613 | 0.097, 0.380 | 0.993, 1.867 |

Validated: the held-out error is the in-sample one within 0.004 (at most 0.0026 median log
error and 0.0038 MAD error on p15), and a third to a half of the host's.

**CoG height offset (#520, p30 = hub + `CMHeight` - drive tyre radius + offset).** The
residual of Reflections' p30 against the physical part has mean 0.0555, median 0.0497, sd
0.0399 m. The offset refitted per fold (median residual) is 0.0488..0.0506. Over the 48 pairs
(m; "host" is the host's CoG over its own hubs, put on the pair's hubs):

| Offset | \|error\| mean | median | sd | bias | MAD error | nearer than host |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| held out (fold median) | 0.0321 | 0.0264 | 0.0406 | +0.0058 | 0.163 | 26/48 |
| held out (fold mean) | 0.0321 | 0.0231 | 0.0408 | +0.0000 | 0.164 | 23/48 |
| shipped 0.052 (in-sample) | 0.0312 | 0.0246 | 0.0399 | +0.0035 | 0.159 | 24/48 |
| none | 0.0565 | 0.0497 | 0.0399 | +0.0555 | 0.287 | 15/48 |
| host's CoG over its hubs | 0.0362 | 0.0247 | 0.0503 | +0.0085 | 0.184 | - |
| host's p30 as it is | 0.1848 | 0.1900 | 0.2459 | -0.0169 | 0.941 | 15/48 |

Validated against no offset (0.0321 against 0.0565 m); against the host's own CoG over its
hubs the gain is small (0.0321 against 0.0362 m, nearer on 26 of 48), since Reflections' CoG
heights above the hubs are similar across cars. 0.052 is kept: within 3.2 mm of every fold's
median (0.0488..0.0506), with virtually the same error (0.0312 vs 0.0321 m).

**Rule W and the front-weight clamp (#519).** Fleet lines (137 cars): p345 = 0.9451 -
0.8308 fw (shipped 0.9448 - 0.8298, fitted on 136), r -0.933, residual sd 0.0150 in-sample,
**0.0154 held out** (mean |error| 0.0119), against 0.0418 for the held-out fleet median; p505
= 3.0345 - 3.8121 fw, r -0.745, residual sd 0.1607 in-sample, **0.1638 held out** (mean
|error| 0.1080), against 0.2406. On the pairs, as ports use them (Forza's front weight, the
lines refitted without the pair's model), MAD error:

| | p345 | p505 | p32 (rule CZ) |
| --- | ---: | ---: | ---: |
| held out, clamp 0.42..0.58 | 0.775 | 0.778 | 0.422 |
| held out, clamp the fold's 5..95% | 0.751 | 0.763 | 0.409 |
| held out, no clamp | 0.950 | 0.886 | 0.533 |
| host (H; p32: the host's offset scaled, CH) | 1.142 | 0.920 | 0.675 |
| set donor (assists / suspension medoid, no rule W) | 1.159 | 0.941 | |

The clamp is the vanilla fleet's 5..95% front weight (full sample 0.4202..0.5753, folds
0.4200..0.4248 / 0.5741..0.5755). Evaluated separately on the exact pairs each clamp binds on:
- Shipped `0.42..0.58` binds on **14/48** pairs: clamped is nearer Reflections' on **13 / 11 /
  12** (p345 / p505 / p32), mean |error| **0.0276 / 0.1265 / 0.0842** against 0.0454 / 0.1814 /
  0.1405 unclamped.
- Fold `5..95%` binds on **19/48** pairs: clamped is nearer Reflections' on **16 / 13 / 16**,
  mean |error| **0.0248 / 0.1093 / 0.0760** against 0.0397 / 0.1556 / 0.1221 unclamped.

Validated: the lines, the clamp and its bounds.

**Rules F and A (#517).** The fleet model and MAD scales are refitted without the pair's
model in each fold. Mean MAD error, median |log error|, nearer than the host:

| p | host | rule F (limit 0.22) | rule A | M | F, no limit |
| --- | --- | --- | --- | --- | --- |
| 13 rolling resistance (F) | 0.597, 0.223 | **0.508**, 0.107, 21 | 0.530, 0.139, 24 | 0.597, 0.193 | 0.491, 0.107 |
| 366 (A) | 0.683, 0.134 | 0.644, 0.143, 20 | **0.545**, 0.130, 21 | 0.937, 0.194 | 0.576, 0.124 |
| 367 lateral stiffness (A) | 0.636, 0.187 | 0.549, 0.151, 27 | **0.401**, 0.103, 29 | 0.654, 0.172 | 0.529, 0.151 |
| 369 longitudinal stiffness (F) | 0.594, 0.111 | **0.475**, 0.092, 26 | 0.433, 0.082, 27 | 0.597, 0.140 | 0.460, 0.092 |

Validated: each shipped rule beats the host's value held out. **The F limit is now
validated and updated (`F_LIMIT = 0.5`, `#517`)**: chosen inside each fold from 0.1, 0.15,
0.22, 0.3, 0.5 and none (one limit for p13 and p369 together), `0.5` wins in **48/48 folds**,
improving held-out MAD error to p13 `0.491` and p369 `0.460` (against `0.508` and `0.475`
with `0.22`). Across the 720 convertible roster cars, `|d| > 0.22` binds on 121 (`p13`) /
50 (`p369`) cars and `|d| > 0.50` bounds 21 (`p13`, max `|d| = 1.14`) / 3 (`p369`, max
`0.70`) extreme spec-difference outliers with zero VO3D anomalies. Verified in game on
`DOD_CHALLENGERSRT8_09` (both `p13` `-0.290` and `p369` `+0.307` bind at `0.22` and unbind at
`0.5`; `0-60` `3.95 s` vs `3.94 s` before / `3.82 s` vanilla, `60-100` `6.40 s` vs `6.44 s`,
`60-0` `19.0 m` vs `19.5 m` / `17.6 m` vanilla). The unused drift dial (`DRIFT_FIT`,
`drift_index`, `FleetModel.predict_target`, off by default, no CLI flag or external callers,
behaviour regression scoring worse than off in both the initial pre-#462 check `8.0 deg vs
5.7` and PR #688's 48-pair re-check `7.5 deg vs 5.9`) is removed (`#517`).

**The rule table (`#522`).** Over the 125-parameter scope (with cockpit hand anchors
`538`/`559` moved to `NOT_HANDLING`), nested selection scores `0.614` (pool `M, F, Z, W`) /
`0.606` (with `A`) against `0.627` for host values (`0.606` shipped). Two structural
findings from inspecting the per-parameter picks: (1) `p538` and `p559` are cockpit driver
hand-anchor offsets (`steering_axle.py`), not handling parameters — moved to `NOT_HANDLING`;
(2) `DRIVE_GROUP` (including `p530`, identically 0 on all AWD/FWD cars) and `FEEL_GROUPS`
are coherent designer-tuned sets copied whole from their donors, not per-parameter regression
targets, and unread non-physics parameters (`p434`, `p452`, `p455`, `p572..p584`, etc.)
should not be overwritten by continuous fits. Over the **14 decoded non-set handling
parameters** in `GROUPS` (`1, 2, 13, 40, 183, 184, 186, 345, 366, 367, 368, 369, 505, 509`),
truly nested outer-fold selection with `F@best_lim` (`0.5` in 48/48 folds) selects:

- `p1` (`spring_rate`): **`A`** in 48/48 folds (`0.517` vs `0.856 M` / `0.815 H`; static sag across all 720 convertible roster cars is safer than `M`: max `0.62` vs `0.75` of suspension travel, 0 sag > travel)
- `p2` (`damper_rate`): **`A`** in 48/48 folds (`0.566` vs `0.752 M` / `0.822 H`)
- `p13` (`rolling_resistance`): **`F@0.5`** in 48/48 folds (`0.491` vs `0.597 H`)
- `p345`, `p505`: **`W`** in 48/48 and 47/48 folds (`0.751` / `0.763` vs `1.142` / `0.920 H`)
- `p366`, `p367`: **`A`** in 48/48 folds (`0.545` / `0.401` vs `0.683` / `0.636 H`)
- `p368` (`tyre_grip`): **`M`** in 48/48 folds in `{M, F, A}` (`44/48 M` + `4/48` identical `Z` when `Z` is in pool; `0.353` vs `0.646 H`)
- `p369` (`tyre_long_stiffness`): kept at **`F@0.5`** (`0.460` vs `0.594 H`): MAD alone picks `A` in 45/48 folds (`F` in 3/48), while repeating the `handling_sim` `60-100` check strictly inside each outer fold's 47 inner pairs selects **`F` in 48/48 outer folds**
- `p509` (`aero_drag`): **`H`** in 48/48 folds (`0.792` vs `0.851 M`; verified in `handling_sim` and in-game top speed)
- `p40, p183, p184, p186`: **`H`** in 48/48 folds

`RULES` is updated to `1: "A"`, `2: "A"`, `355: "A"`, and `509` removed (`H`), resolving `#522`.

**Feel-set donors (`#522`).** Weighted feel-set error per held-out pair (the parameters of
`FEEL_GROUPS` whose rule is H, without p355 and p358), for the medoid of n hosts of the
car's drivetrain within y model years:

| Donors | 5 years | 10 years | 15 years | 20 years | any |
| --- | ---: | ---: | ---: | ---: | ---: |
| 3 hosts | 0.527 | 0.525 (before) | 0.535 | 0.531 | 0.541 |
| 4 hosts | 0.490 | 0.488 | 0.503 | 0.500 | 0.498 |
| 5 hosts | 0.484 | 0.467 | 0.466 | **0.466** (shipped) | 0.478 |
| the host's own sets | 0.610 | | | | |

Chosen inside each fold, nested selection takes **5 hosts in 48/48 folds** (20 years modal in
30 folds, 15 in 11, 10 in 7), held out **`0.470`** (beats the host's sets on 33/48; 3h/10y on
29/48). Updated to `FEEL_DONOR_COUNT = 5`, `FEEL_YEAR_WINDOW = 20` (`#522`). On
`PAG_Huayra_12`, the 5-host medoid outvotes the 1997 McLaren F1 (`224`), picking Corvette ZR1
(`163`, `p380 = 0.6`, `p390 = 3.0`) steering and keeping Zonda (`232`) assists/suspension;
verified in game below (lifted handbrake `37.4 deg` vs `50.0 deg` on `3h/10y` and `44.4 deg`
vanilla, with identical settled CoG).

**AWD split default (#522).** An AWD port takes its drivetrain donor's p371; the default
applies only without an AWD host or donor. All 24 AWD vanilla cars with specs are usable
hosts (host_select excludes by category and converter problems, not by car), so every AWD
port has an AWD donor: the default is reached on 0 of the 14 AWD pairs and on no roster
car in normal builds (`drive_set=True`; disabling `drive_set=False` hits `AWD_SPLIT` on 4
AWD pairs: IDs 196, 228, 255, 279). Over the 14 AWD pairs, |error| of p371:

| Value | mean | median | bias |
| --- | ---: | ---: | ---: |
| AWD fleet median, held out (0.25 in every fold) | 0.0357 | 0.0500 | -0.0071 |
| 0.3 (before) | 0.0429 | 0.0500 | +0.0429 |
| drivetrain donor's split (the rule) | 0.0607 | 0.0500 | -0.0107 |
| host's split | 0.1214 | 0.1000 | -0.0857 |
| Forza, 1 - `RearToqueSplit` | 0.1264 | 0.1250 | +0.1264 |

The default is now the held-out-validated fleet median, 0.25 (`handling_dsf.AWD_SPLIT`);
no normal port (`drive_set=True`) changes. The drivetrain donor's split itself misses by
more than the plain median (0.0607 against 0.0357): it comes with the donor's whole
drivetrain set (derived, audit row 26), which this note doesn't revisit.

**Peak torque TP (p18) and legacy `TORQUE_FIT` (#516).** Every `handling_sim` check in this
section varies only the parameter under test on a strictly zero-leakage per-fold simulator
base assembled without calling `handling_dsf.build()` (no in-sample constants or full-fleet
fits): decoded Forza/DSF values (`p0`, `p42`, `p160`, `p360`, `p516`, `GF` gearing),
drivetrain donor outside `p.group` (`DRIVE_GROUP`), fold-refitted rule W (`p345` line and
5..95% clamp without `p.group`), nested per-fold selections (`F_LIMIT = 0.5` in 48/48 folds,
rules `p13 = F`, `p369 = F`, `p509 = H` in 48/48 folds, feel donors `5 hosts, 20/15/10 years`
in 30/11/7 folds), and fold-refitted `TP47` / `R` / donor-scaled `p358`. Over the 48 pairs,
one car (`250 CHE_VOLT_11`) is DSF's only single-gear EV (`p282 = 1`, `p42 = 2000`,
`p361 = 0.744`, `p18 = 2500`, 5x normal multi-gear `p18`), which pulls unconstrained OLS
slopes (`full OLS 48`: `(3.8251, 0.1379, 0.3325)`, folds `3.4753..4.2808`,
`-0.0247..0.2783`, `0.2157..0.5659`). Filtering training rows by `p282 > 1` (multi-gear
cars, 47 pairs) gives `full OLS 47`: `(3.4753, -0.0247, 0.5659)` (folds `3.3516..3.7318`,
`-0.0800..0.0181`, `0.5316..0.5864`). Refitting the current 45 pairs (without Volt, F-350
and Q7) gives `(3.2699, 0.1023, 0.4639)` (folds `3.0972..3.5723`, `0.0121..0.1673`,
`0.4218..0.5107`), whereas shipped `TORQUE_POWER_FIT = (3.2354, 0.1211, 0.4497)` came from
the pre-#688 45 pairs before the Challenger (`172 -> 173`) and Jaguar
(`JAG_33_XKR_10 -> JAG_XKRS_12`) pair fixes (pre-#688 45-pair OLS gives
`(3.2367, 0.1196, 0.4512)`). Scored on **all 48 pairs** (and on the 47 multi-gear pairs),
with `handling_sim` rolling-start completions (`n/47` for 60-100, `n/16` for 60-150;
matched-pair means `m=cand/base` and win/loss against `host (H)`):

| Rule | \|log\| med (IQR), mean (48) | MAD (48 / 47) | >H | `60-100` [n/47] (vs H) | `v20` mph | `v60` mph |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| **TP held-out (48)** | **0.0758** (0.034..0.130), **0.1370** | **0.709 / 0.511** | 32/48 | **0.098 / 0.168** [47/47] (27+/18-) m=0.145/0.187 | **4.6 / 5.1** | **4.6 / 5.5** |
| **TP held-out (47)** | **0.0727** (0.029..0.105), **0.1183** | **0.642 / 0.443** | 33/48 | **0.101 / 0.165** [46/47] (24+/22-) m=0.165/0.187 | **4.7 / 5.9** | **5.0 / 5.9** |
| **TP held-out (45)** | **0.0633** (0.038..0.103), **0.1193** | **0.652 / 0.453** | 34/48 | **0.097 / 0.171** [47/47] (25+/20-) m=0.163/0.187 | **4.7 / 5.6** | **5.0 / 5.8** |
| TP shipped (in) | 0.0570 (0.031..0.098), 0.1147 | 0.633 / 0.434 | 35/48 | 0.101 / 0.173 [47/47] (23+/20-) m=0.164/0.187 | 4.7 / 5.7 | 5.1 / 5.9 |
| T held-out (48) | 0.0780 (0.036..0.156), 0.1540 | 0.812 / 0.616 | 26/48 | 0.128 / 0.212 [47/47] (19+/26-) m=0.183/0.187 | 4.7 / 5.6 | 4.3 / 5.5 |
| T held-out (47) | 0.0837 (0.041..0.157), 0.1487 | 0.802 / 0.606 | 29/48 | 0.153 / 0.231 [47/47] (18+/28-) m=0.202/0.187 | 6.7 / 6.6 | 5.0 / 6.0 |
| T shipped (in) | 0.0754 (0.045..0.136), 0.1427 | 0.796 / 0.600 | 30/48 | 0.149 / 0.229 [47/47] (18+/28-) m=0.199/0.187 | 5.6 / 5.9 | 4.9 / 5.8 |
| host (H) | 0.0835 (0.065..0.185), 0.1659 | 0.874 / 0.680 | — | 0.102 / 0.187 [46/47] | 5.2 / 6.2 | 4.8 / 6.0 |
| fleet pred (A) | 0.0980 (0.044..0.171), 0.1546 | 0.835 / 0.640 | 28/48 | 0.178 / 0.245 [47/47] (19+/27-) m=0.216/0.187 | 6.6 / 6.7 | 5.0 / 6.1 |
| fleet shift (F) | 0.1044 (0.035..0.149), 0.1601 | 0.918 / 0.724 | 23/48 | 0.147 / 0.228 [47/47] (17+/27-) m=0.209/0.187 | 4.8 / 6.1 | 5.0 / 6.1 |
| host x mass (M) | 0.1102 (0.078..0.221), 0.2029 | 1.140 / 0.951 | 19/48 | 0.217 / 0.327 [46/47] (15+/30-) m=0.308/0.190 | 6.7 / 10.1 | 6.6 / 9.2 |
| Forza derived | 0.6044 (0.468..0.709), 0.6165 | 2.351 / 2.188 | 2/48 | 1.327 / 1.351 [20/47] (0+/20-) m=1.351/0.177 | 46.8 / 46.0 | 43.9 / 44.1 |
| pace | 0.1018 (0.066..0.228), 0.1853 | 0.983 / 0.791 | 22/48 | 0.135 / 0.193 [46/47] (19+/27-) m=0.193/0.187 | 5.6 / 6.8 | 5.0 / 6.7 |

**Validated (`TP`) and retired (`TORQUE_FIT`, `#516`):** under zero-leakage grouped LOO (all
48 pairs with zero exclusions, 47 multi-gear pairs, and the 45-pair fit rule alike), `TP`
beats every baseline (`H`, `M`, `F`, `A`, `TORQUE_FIT`, Forza-derived, `pace`) on parameter
error and beats `H`/`A`/`F`/`M`/Forza/`pace` on zero-leakage `handling_sim` `60-100`, `v20`
and `v60` (on matched `60-150`, `TP47` trails `H` 0.242 vs 0.199). `TORQUE_POWER_FIT` stays
unchanged (within 0.009 MAD of the held-out multi-gear folds) and its `TODO(fit, #516)`
marker becomes a citation. Legacy `handling.TORQUE_FIT` (`--handling forza`) beat `H`
slightly on parameter MAD (`0.812 / 0.802` vs `0.888`), lost to `H` on `handling_sim`
`60-100` win/loss (`20+/25-` for `T48`, `19+/27-` for `T47`; full-completion mean `0.212 /
0.230`), and trailed `TP` on parameter error, `60-100` and `v20`, so `handling.py` retires
`TORQUE_FIT` and shares `TORQUE_POWER_FIT` (`torque_power_rule`) with `handling_dsf.py`,
closing the last `TODO(fit, #516)` marker in the codebase.

**Engine inertia R (p355, #516).** Rule R sets `p355 = fleet median(p355 / p18) x new p18`.
The fold median ratio is `1.600e-5` in all 48 folds. Using each fold's zero-leakage `TP`
for `p18`, over all 48 pairs (and 47 multi-gear pairs) and varying `p355` on the
zero-leakage nested base in `handling_sim` (win/loss against `engine medoid (nested)`):

| Rule | \|log\| med (IQR), mean (48) | MAD (48 / 47) | >H / >med | `60-100` [n/47] (vs med) | `60-150` [n/16] (vs med) | `v20` mph | `v60` mph |
| --- | --- | ---: | ---: | --- | --- | ---: | ---: |
| **R (fold TP47)** | 0.203 (0.123..0.470), 0.335 | **0.845 / 0.650** | 25 / 26 | 0.101 / 0.165 [46/47] (15+/14-) | 0.171 / 0.239 [15/16] (5+/9-) | 4.7 / 5.9 | 5.0 / 5.9 |
| engine medoid (nested) | 0.201 (0.105..0.369), 0.288 | **0.714 / 0.517** | 12 / — | 0.107 / 0.163 [46/47] | 0.162 / 0.236 [15/16] | 4.8 / 5.9 | 5.0 / 5.9 |
| engine medoid (3h,10y, family kept) | 0.223 (0.087..0.405), 0.284 | 0.733 / 0.536 | 10 / 8 | 0.110 / 0.169 [46/47] (3+/12-) | 0.162 / 0.238 [15/16] (1+/2-) | 4.9 / 5.9 | 5.0 / 5.9 |
| host (H) | 0.223 (0.087..0.317), 0.285 | 0.747 / 0.550 | — / 12 | 0.106 / 0.167 [46/47] (7+/15-) | 0.162 / 0.239 [15/16] (2+/5-) | 4.8 / 5.9 | 5.0 / 5.9 |
| drive donor | 0.223 (0.093..0.317), 0.281 | 0.733 / 0.536 | 3 / 11 | 0.109 / 0.168 [46/47] (6+/16-) | 0.162 / 0.239 [15/16] (2+/5-) | 4.8 / 5.9 | 5.0 / 5.9 |
| drive donor x p18 | 0.174 (0.075..0.333), 0.275 | **0.693 / 0.494** | 23 / 27 | 0.101 / 0.164 [46/47] (17+/12-) | 0.168 / 0.239 [15/16] (3+/6-) | 4.8 / 5.9 | 5.0 / 5.9 |
| fleet pred (A) | 0.176 (0.117..0.295), 0.260 | **0.684 / 0.486** | 26 / 28 | 0.104 / 0.167 [46/47] (11+/18-) | 0.165 / 0.237 [15/16] (5+/9-) | 4.8 / 5.9 | 5.0 / 5.9 |
| fleet shift (F) | 0.244 (0.120..0.408), 0.311 | 0.852 / 0.658 | 19 / 23 | 0.101 / 0.166 [46/47] (16+/19-) | 0.171 / 0.241 [15/16] (4+/8-) | 4.9 / 5.9 | 5.0 / 5.9 |
| fleet median | 0.201 (0.087..0.318), 0.286 | 0.714 / 0.517 | 22 / 21 | 0.107 / 0.168 [46/47] (15+/20-) | 0.171 / 0.237 [15/16] (5+/8-) | 4.8 / 5.9 | 5.0 / 5.9 |
| Forza inertia | 0.727 (0.411..1.032), 0.775 | 1.288 / 1.103 | 11 / 9 | 0.115 / 0.179 [46/47] (22+/23-) | 0.180 / 0.233 [15/16] (8+/6-) | 4.7 / 5.8 | 5.0 / 5.9 |

**Replaced (`R -> A`, `#516`):** R fails held-out parameter validation (`0.845` against
`0.684` for `A`, `0.693` for `drive_donor x p18`, `0.714` for nested medoid). Inside the
truly nested outer-fold selection over `{R, H, medoid, donor x p18, A}`, best-MAD chooses
**`A` in 38/48 folds** (`donor x p18` in 10/48), while applying the 10%-vs-`H` table gate
chooses `H` in 42/48 folds (`A` in 6/48) because `A`'s 8.5% MAD reduction vs `H` (`0.684`
vs `0.747`) sits below 10%. Because `p355` is replacing failed rule `R` (`0.845`) rather than
adding a rule over `H`, `fleet pred (A)` is the #1 held-out candidate (`0.684 / 0.486`,
`|log|` mean `0.260`, beats host on 26/48 and nested medoid on 28/48) and matches `R` in
`handling_sim` and in-game launches (below). `RULES[355] = "A"` replaces rule R.

**Engine friction (p358, #462 / #516).** In `FUN_008C3CF0` net engine torque is
`0.25 x p18 x curve(w) - ((p359 x |w| + p358) x w + p357)`. Across all 137 four-wheel
vanilla cars with specs, `p359 == 0` on 137/137 and `p357 == 0` on 130/137 (non-zero only
on 7 heavy trucks/vans/Volt), so at redline `p42` the dimensionless friction fraction of
peak torque is `ff = 4 x p358 x p42 / p18`. Across those 137 vanilla cars, `ln(p18 / p42)`
correlates with `ln(p358)` at `r = +0.910` (`R² = 0.828`, vs `0.657` for `Specs` alone),
with additional systematic variance from mass `p0` (`r(ln ff, ln p0) = +0.370`: light cars
sit at `ff ~ 0.16..0.21`, heavy trucks/buses `0.40..0.55`), redline curve knot `p523`
(`r = +0.219`), and `power_kW`. The previous `donor x p18` rule failed for two reasons:
(1) it copied the single drivetrain donor's `ff` verbatim (so `274 VW_Scirocco_2010_Civ`,
a nerfed civilian car with `ff = 0.468` vs `0.260` on `275 VW_Scirocco_2010_rally`, gave
`VW_SciroccoR_11` `p358 = 0.00996` and `10.7 s` 60–100 mph), and (2) it omitted redline
`p42`, choking high-revving ports paired with lower-redline economy donors (`HON_CivicSi_99`,
`HON_IntegraR_00`, `ALF_33Stradale_68` all reached `ff = 0.54..0.57` and stalled below 100
mph). Fitting `ln(p358)` by ridge regression (`1e-3`) on
`[1, ln(p18), ln(p42), ln(p0), ln(p523), ln(power_kW)]` over multi-gear (`p282 > 1.5`)
vanilla cars (`FleetModel.predict_p358`; full-fleet slopes `+1.2094, -0.5448, +0.2631,
+0.5611, -0.2353`, intercept `-8.4984`, tight across all 48 LOO folds) wins #1 of all 13
candidates under zero-leakage grouped LOO over all 48 pairs (varying `p358` on the
zero-leakage nested base in `handling_sim`, win/loss against `engine medoid (nested)`):

| Rule | \|log\| med (IQR), mean (48) | MAD (48 / 47) | `60-100` [n/47] (vs med) | `60-150` [n/16] | `v20` mph | `v60` mph |
| --- | --- | ---: | --- | --- | ---: | ---: |
| **engine fit (#462)** | **0.228** (0.097..0.406), **0.307** | **1.305 / 1.120** | **0.088 / 0.162** [46/47] (28+/17-) | **0.143 / 0.156** [11/16] | **4.7 / 6.0** | **4.9 / 5.8** |
| donor x p18 (before) | 0.284 (0.110..0.400), 0.339 | 1.495 / 1.314 | 0.101 / 0.166 [46/47] (28+/15-) | 0.171 / 0.240 [15/16] | 4.7 / 5.9 | 5.0 / 5.9 |
| donor unscaled | 0.288 (0.115..0.432), 0.346 | 1.529 / 1.349 | 0.121 / 0.206 [46/47] (12+/11-) | 0.190 / 0.203 [13/16] | 5.4 / 6.7 | 5.1 / 6.6 |
| host (H) | 0.288 (0.115..0.422), 0.345 | 1.501 / 1.320 | 0.096 / 0.197 [46/47] (13+/8-) | 0.184 / 0.194 [13/16] | 4.9 / 6.7 | 5.8 / 6.8 |
| host x p18 | 0.299 (0.109..0.400), 0.348 | 1.517 / 1.337 | 0.101 / 0.164 [46/47] (29+/15-) | 0.130 / 0.181 [14/16] | 4.7 / 5.7 | 5.1 / 6.1 |
| engine medoid (nested) | 0.223 (0.118..0.406), 0.321 | 1.354 / 1.170 | 0.121 / 0.186 [45/47] | 0.162 / 0.223 [14/16] | 5.8 / 7.2 | 5.4 / 6.7 |
| engine medoid (3h,10y, family kept) | 0.223 (0.118..0.406), 0.319 | 1.361 / 1.177 | 0.089 / 0.184 [45/47] (8+/6-) | 0.257 / 0.250 [15/16] | 5.6 / 7.2 | 5.8 / 6.9 |
| R (fleet ratio) | 0.197 (0.059..0.418), 0.334 | 1.413 / 1.231 | 0.149 / 0.231 [47/47] (17+/26-) | 0.161 / 0.311 [8/16] | 5.9 / 8.0 | 5.4 / 7.4 |
| fleet pred (A) | 0.255 (0.129..0.411), 0.326 | 1.439 / 1.257 | 0.101 / 0.170 [44/47] (23+/21-) | 0.157 / 0.165 [13/16] | 5.3 / 7.0 | 4.8 / 7.2 |
| fleet shift (F) | 0.306 (0.152..0.485), 0.367 | 1.727 / 1.551 | 0.113 / 0.177 [45/47] (21+/20-) | 0.168 / 0.239 [13/16] | 4.7 / 7.2 | 5.7 / 7.3 |
| fleet median | 0.288 (0.118..0.470), 0.342 | 1.494 / 1.313 | 0.134 / 0.224 [45/47] (18+/18-) | 0.127 / 0.151 [11/16] | 6.5 / 8.9 | 5.4 / 8.8 |

Matched head-to-head (`engine fit (#462)` vs each baseline on the exact intersection of
pairs where both rules and vanilla reach the target speed):

| Comparison | `60-100` matched mean (n, W/L) | `60-150` matched mean (n, W/L) | `v20` mean (W/L) | `v60` mean (W/L) |
| --- | --- | --- | --- | --- |
| vs donor x p18 (before) | **0.162 vs 0.166** (n=46, 23+/23-) | **0.156 vs 0.202** (n=11, 7+/4-) | 6.0 vs 5.9 (24+/24-) | **5.8 vs 5.9** (27+/21-) |
| vs host (H) | **0.162 vs 0.197** (n=46, 25+/19-) | **0.166 vs 0.199** (n=10, 6+/4-) | **6.0 vs 6.7** (26+/22-) | **5.8 vs 6.8** (29+/19-) |
| vs donor unscaled | **0.162 vs 0.206** (n=46, 26+/18-) | **0.166 vs 0.221** (n=10, 6+/4-) | **6.0 vs 6.7** (28+/20-) | **5.8 vs 6.6** (29+/19-) |
| vs engine medoid (nested) | **0.152 vs 0.186** (n=45, 28+/17-) | **0.135 vs 0.245** (n=10, 8+/2-) | **6.0 vs 7.2** (28+/20-) | **5.8 vs 6.7** (31+/17-) |
| vs engine medoid (3h,10y, family kept) | **0.152 vs 0.184** (n=45, 23+/20-) | **0.156 vs 0.240** (n=11, 8+/3-) | **6.0 vs 7.2** (28+/20-) | **5.8 vs 6.9** (33+/15-) |
| vs host x p18 | **0.162 vs 0.164** (n=46, 24+/22-) | **0.156 vs 0.181** (n=11, 6+/5-) | 6.0 vs 5.7 (22+/26-) | **5.8 vs 6.1** (25+/23-) |
| vs fleet pred (A) | **0.130 vs 0.170** (n=44, 19+/17-) | 0.156 vs 0.148 (n=11, 6+/5-) | **6.0 vs 7.0** (27+/21-) | **5.8 vs 7.2** (29+/19-) |
| vs fleet shift (F) | **0.140 vs 0.177** (n=45, 23+/21-) | **0.156 vs 0.260** (n=11, 8+/3-) | **6.0 vs 7.2** (27+/21-) | **5.8 vs 7.3** (30+/18-) |
| vs R (fleet ratio) | **0.162 vs 0.220** (n=46, 32+/13-) | **0.107 vs 0.311** (n=8, 5+/3-) | **6.0 vs 8.0** (33+/15-) | **5.8 vs 7.4** (38+/10-) |
| vs fleet median | **0.154 vs 0.217** (n=45, 34+/9-) | 0.156 vs 0.151 (n=11, 8+/3-) | **6.0 vs 8.9** (32+/16-) | **5.8 vs 8.8** (35+/13-) |

**Validated (`engine fit`, `#462` / `#516`):** `FleetModel.predict_p358` achieves the lowest
parameter error of all 13 rules (MAD `1.305 / 1.120`, `|log|` mean `0.307 / 0.261`, beating
host on `28/48` and nested engine medoid on `30/48`) and beats `donor x p18`, `host`,
`donor unscaled`, and both medoids on `handling_sim` `60-100`, matched `60-150`, and `v60`.
Replaces `donor x p18` and resolves `TODO(fit, #516)`.

**Torque curve feel medoid (`p522..p524`) and aerodynamic drag 3-host median (`p509`, #462).**
Single-parameter decomposition on `ALF_MiTo_09` (LOO on host `127 Giulietta`: `13.00 s`
model / `13.24 s` in game vs vanilla `8.92 / 9.29 s`) showed that exact vanilla `p358`
recovered only `0.84 s`; the remaining gap came from `127 Giulietta`'s bottom-5% torque
curve (`p524 = 0.316, p523 = 0.65` vs MiTo's `0.528, 0.70`: `-2.72 s`) and high aero drag
(`p509 = 0.035` vs MiTo's `0.020`: `-2.16 s`). The same host-outlier effect also slowed
LOO `AUD_Q7_09` (host `255 RS6`, `p523 = 0.417`: `-8.04 s`), `PON_GTOJUDGE_69` (`234
Lemans`, `p523 = 0.50`: `-3.00 s`), `CAD_CTSV_09` (`206 XF-R`, `p524 = 0.350`), and LOO
`VW_SciroccoR_11` on `127`. Two validated roster-wide rules fix this without per-car
exceptions:
- **`FEEL_GROUPS["torque_curve"] = (522, 523, 524)`** (5-host feel medoid, keeping host on
  same-model / family hosts): cuts held-out MAD on all three knots over the 48 pairs
  (`p522: 0.540 -> 0.474`, `p523: 0.893 -> 0.785`, `p524: 1.031 -> 0.871`) and raises nested
  `5h/20y` feel-donor selection from `30/48` to `38/48` folds. (Forza's own normalized
  torque curve failed held-out testing because turbo flat plateaus peak at ~1600 rpm, e.g.
  slowing `AUD_TTRS_10` from `6.12` to `10.64 s`.)
- **Aerodynamic drag `p509` 3-host median (`DRAG_DONOR_COUNT = 3`, keeping host on
  same-model / family hosts):** zero-leakage grouped LOO over all 48 pairs on the
  zero-leakage nested base (win/loss and matched means against `host (H)`):

| Rule | MAE / med | MAD | >H | `60-100` [n/47] (vs H) | `60-150` [n/16] (vs H) | `v20` mph | `v60` mph | `v60 < 0.9 p160` |
| --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: |
| host x mass (M) | 0.01410 / 0.01278 | 0.851 | 15/48 | 0.112 / 0.168 [46/47] (11+/11-) | 0.125 / 0.197 [13/16] (9+/4-) m=0.197/0.209 | 5.0 / 6.1 | 4.7 / 6.1 | 16 |
| host (H) | 0.01317 / 0.01500 | 0.792 | — | 0.101 / 0.166 [46/47] | 0.171 / 0.240 [15/16] | 4.7 / 5.9 | 5.0 / 5.9 | 16 |
| **3-host median (N3, fam)** | **0.01106 / 0.01000** | **0.671** | 15/48 | 0.109 / 0.168 [46/47] (9+/11-) | **0.171 / 0.201** [15/16] (5+/2-) m=0.201/0.240 | 5.5 / 6.1 | 5.0 / 6.1 | **15** |
| 3-host median (N) | 0.01044 / 0.01000 | 0.638 | 21/48 | 0.115 / 0.175 [46/47] (10+/16-) | 0.171 / 0.188 [15/16] (6+/2-) m=0.188/0.240 | 4.9 / 6.0 | 5.0 / 6.0 | 15 |
| fleet shift (F) | 0.01411 / 0.01081 | 0.851 | 18/48 | 0.108 / 0.172 [46/47] (16+/17-) | 0.117 / 0.188 [13/16] (9+/4-) m=0.188/0.209 | 5.1 / 6.1 | 5.0 / 6.1 | 16 |
| fleet pred (A) | 0.01350 / 0.01189 | 0.810 | 26/48 | 0.133 / 0.187 [46/47] (13+/26-) | 0.230 / 0.236 [15/16] (7+/8-) m=0.236/0.240 | 5.7 / 6.5 | 5.6 / 7.0 | 14 |
| fleet median | 0.01446 / 0.01200 | 0.875 | 23/48 | 0.104 / 0.168 [46/47] (20+/17-) | 0.231 / 0.284 [15/16] (6+/9-) m=0.284/0.240 | 5.6 / 6.8 | 5.4 / 6.7 | 10 |
| Forza drag | 0.01372 / 0.01447 | 0.816 | 25/48 | 0.123 / 0.181 [46/47] (14+/22-) | 0.186 / 0.252 [14/16] (7+/7-) m=0.252/0.233 | 5.7 / 6.8 | 5.8 / 7.1 | 11 |

**Validated (`N3, fam`, `#462`):** the 3-host median (keeping the host on same-model and
same-family hosts) cuts `p509` MAD error by 15.3% vs `H` (`0.671` vs `0.792`, MAE `0.01106`
vs `0.01317`), cuts matched `60-150` from `0.240` to `0.201` (`5+/2-`), preserves exact
top-speed `p509` on LOO `NIS_GTR_12` (`0.035`) and `AUD_TTRS_10` (`0.035`), and avoids
the body-class dilution of the 5-host median (`N5` degraded `60-150` and `v20/v60`).

**Combined zero-leakage full-pipeline validation (`tools/re/handling_heldout.py --only combined`,
2026-12-21).** Evaluating all 151 scored handling parameters (`NOT_HANDLING` with `538`/`559`)
and `handling_sim` end-to-end with zero leakage (fold-refitted inertia, CoG, W, TP47,
`p358` engine fit, `FleetModel`, donor scales and neighbors). **Strictly nested out-of-fold**
rows repeat every choice (`F_LIMIT`, feel `(n, years)`, 10%-gated table rules, inner-fold
`handling_sim` `60-100` selection for `p369`, and `p355` candidate selection) strictly inside
each outer fold's 47 inner pairs alone:

- Outer-fold nested picks (48 folds): `F_LIMIT = 0.5` (**48/48**); feel **5 hosts** in 48/48
  (`20y` **38**, `15y` 9, `10y` 1 — up from `30/11/7` before `torque_curve`); `p369`
  inner-fold `handling_sim` **`F` (48/48)**; `p355` best-MAD **`A` (38)** / `donor x p18` (10).

| Pipeline | Weighted MAD mean / med (IQR) | `60-100` [n/47] (matched vs bef #462) | `60-150` [n/16] (matched vs bef #462) | `v20` mph | `v60` mph | `v60 < 0.9 p160` |
| --- | --- | --- | --- | ---: | ---: | ---: |
| *Strictly nested out-of-fold:* | | | | | | |
| **nested OOF (`#462`, `p355` best-MAD)** | **0.612 / 0.562** (0.481..0.711) | **0.105 / 0.141** [46/47] (0.141/0.166) | **0.158 / 0.169** [13/16] (0.169/0.224, 10+/3-) | **4.3 / 4.8** | **4.2 / 4.8** | **11** |
| *Descriptive fixed configurations:* | | | | | | |
| host (H, no feel/table) | 0.678 / 0.655 (0.540..0.766) | 0.155 / 0.218 [47/47] (0.202/0.166) | 0.191 / 0.191 [14/16] (0.191/0.214) | 5.4 / 6.1 | 4.9 / 6.0 | 15 |
| before #516/#522 (`0.22`, `3h/10y`, `1/2/509=M`, `355=R`) | 0.640 / 0.601 (0.510..0.737) | 0.141 / 0.179 [47/47] (0.177/0.166) | 0.173 / 0.204 [13/16] (0.204/0.206) | 5.4 / 5.9 | 4.7 / 6.0 | 16 |
| before #462 (`0.5`, `5h/20y`, `1/2/355=A`, `509=H`, `don358`) | 0.615 / 0.572 (0.487..0.730) | 0.104 / 0.166 [46/47] | 0.149 / 0.235 [15/16] | 4.8 / 5.9 | 4.9 / 5.9 | 16 |
| **shipped (`#462`: `fit358`, `curv_med`, `N3`)** | **0.610 / 0.566** (0.481..0.701) | **0.111 / 0.142** [46/47] (0.142/0.166) | **0.151 / 0.166** [13/16] (0.166/0.224, 10+/3-) | **4.3 / 4.7** | **4.2 / 4.7** | **12** |

Every end-to-end metric improves over `before #462`: 151-pid weighted MAD drops `0.615 -> 0.610`
(strict OOF `0.612`, median `0.572 -> 0.562`), `60-100` mean log error drops 14.5% (`0.166 ->
0.142`, strict OOF `0.141`), matched `60-150` drops 26% (`0.224 -> 0.166`, `10+/3-`), `v20`
drops `5.9 -> 4.7 mph` (`25+/23-`), `v60` drops `5.9 -> 4.7 mph` (`28+/20-`), and pairs
stalling below `0.90 x p160` drop from `16` to `12` (strict OOF `11`). Key LOO pairs
(`handling_sim` `60-100` before -> after vs vanilla): `ALF_MiTo_09` `12.92 -> 9.20 s` (van
`8.92 s`), `VW_SciroccoR_11` on `127` `8.72 -> 7.16 s` (van `5.44 s`), `AUD_Q7_09` `18.48 ->
11.24 s` (van `7.84 s`), `CAD_CTSV_09` `7.52 -> 6.56 s` (van `6.68 s`), `JAG_ETYPE_61`
`8.44 -> 6.68 s` (van `6.40 s`), `MAS_GRANTURISMOS_10` `6.48 -> 5.16 s` (van `5.28 s`),
`AUD_TTRS_10` `6.12 -> 5.52 s` (van `4.76 s`), `NIS_GTR_12` `4.04 -> 4.20 s` (van `4.16 s`).

**Full 723-car offline roster check (`#462`, 4 ISOs + 16 FM4 DLC packs, merged gamedb):**
723 convertible cars (`43` same-model untouched, `680` non-same-model updated: `p358` on
680, `torque_curve` on 405, `p509` on 303), **0** NaN/negative/non-positive VO3D anomalies.
Dimensionless redline friction fraction `ff = 4 x p358 x p42 / p18`:
- **FWD** (`n=115`): `ff` p90 `0.468 -> 0.301`, max `0.569 -> 0.313`, `ff > 0.38`: **`29 -> 0`**;
  `sim/forza 60-100` median `0.906 -> 0.779`, p90 `1.222 -> 1.010`; stalls (`<20 s` Forza): `6 -> 3`.
- **RWD** (`n=460`): `ff` p90 `0.358 -> 0.280`, max `0.617 -> 0.308`, `ff > 0.38`: **`29 -> 0`**;
  `sim/forza 60-100` median `0.932 -> 0.891`, p90 `1.222 -> 1.124`; stalls: `8 -> 2`.
- **AWD** (`n=105`): `ff` p90 `0.360 -> 0.297`, max `0.438 -> 0.303`, `ff > 0.38`: **`4 -> 0`**;
  `sim/forza 60-100` median `0.849 -> 0.854`, p90 `1.244 -> 1.216`; stalls: `1 -> 1`.
- Total roster cars with `ff > 0.38`: **`62 -> 0`**; total stalls (`<20 s` Forza): **`15 -> 6`**.
- Production watchlist (`handling_sim` `60-100` before -> after): `VW_SciroccoR_11` (host `274`)
  `9.56 -> 6.04 s` (vanilla `5.44 s`; `p358 0.00996 -> 0.00580`), `HON_CivicSi_99` (`179`)
  `STALL -> 8.72 s` (`v60 98.5 -> 115.5 mph`), `HON_IntegraR_00` (`258`) `STALL -> 6.24 s`
  (`v60 99.6 -> 129.5 mph`), `ALF_33Stradale_68` (`161`) `STALL -> 3.44 s` (`v60 86.7 ->
  137.7 mph`), `MIT_FTO_98` (`171`) `22.12 -> 8.00 s`, `VW_PoloGTI_11` (`274`) `16.20 ->
  8.72 s`, `VW_GolfGTI_10` (`274`) `10.56 -> 6.84 s`, `BMW_M5_12` `4.16 -> 4.40 s`,
  `BUG_VeyronSS_11` `2.92 -> 3.24 s`.

**In-game VM verification (`#462`; confirmed-runtime, 2026-12-21).** Paired headless VM
dyno (`run-series.ps1 -Vm -Dyno -DynoKeys 'Up:25,Down:6' -DynoRuns 1`, 0 crashes across all
runs): (1) real `port_batch build` ports before (`vm1-20261221-072559`) vs after
(`vm1-20261221-073331`) with `-Asi out\asi\dsfcars.asi`, plus vanilla `275`; (2) same-body
LOO VO3D archives on `275` (`VW_SciroccoR_11` on host `274`: `vm2-20261221-074102` vanilla,
`vm2-20261221-074412` before, `vm2-20261221-074728` after); and (3) same-body LOO VO3D
archives on `ALF_MiTo_09` (host `127 Giulietta`, cloned `128 -> 304` to avoid the Story
save's resident `128`: `vm1-20261221-075236` vanilla, `vm1-20261221-075511` before,
`vm1-20261221-075743` after):

| Car (ID, host) | 0-60 s (van / bef / aft) | 0-100 s | **60-100 s** | `mph@20s` | `top_mph` | `60-0 m` |
| --- | --- | --- | --- | --- | --- | --- |
| `VW_SciroccoR_11` (port ID 1, host `274`) | 3.75 / 5.69 / **4.16** | 9.26 / 15.78 / **10.60** | 5.51 / 10.09 / **6.44** | 131.6 / 110.6 / **130.6** | 132.8 / 116.8 / **133.0** | 20.2 / 21.0 / 21.3 |
| `VW_SciroccoR_11` (LOO body `275`, host `274`) | 3.75 / 5.74 / **4.25** | 9.26 / — / **10.61** | 5.51 / — / **6.36** | 131.6 / — / **130.9** | 132.7 / 95.7* / **133.2** | 20.4 / 21.1 / 22.3 |
| `ALF_MiTo_09` (LOO body `304`, host `127`) | 4.63 / 5.93 / **5.84** | 13.92 / — / **16.04** | 9.29 / — (13.2†) / **10.20** | 113.6 / — / **109.7** | 115.7 / 96.4* / **112.9** | 18.8 / 22.2 / 22.1 |
| `HON_CivicSi_99` (port ID 3, host `179`) | — / 7.44 / **5.01** | — / — / **14.16** | — / — / **9.15** | — / — / **112.8** | — / 66.3* / **113.2** | — / 75.9* / 22.0 |
| `BMW_M5_12` (port ID 4, RWD control) | — / 3.30 / 3.42 | — / 7.79 / 8.14 | — / 4.49 / 4.72 | — / 141.0 / 137.6 | — / 147.7 / 139.7* | — / 16.9 / 17.7 |
| `BUG_VeyronSS_11` (port ID 5, AWD control) | — / 2.07 / 1.88 | — / 4.99 / 5.32 | — / 2.92 / 3.44 | — / 177.8 / 169.3 | — / 183.0 / 176.2 | — / 15.9 / 16.4 |

(*Stopped or peaked before 25 s: `HON_CivicSi_99` before stalled at 66.3 mph in 8.7 s;
`275`/`304` before peaked at 95.7/96.4 mph at 13.8/17.0 s without reaching 100 mph; `BMW_M5_12`
after peaked at 22.15 s. †Original `#462` `vm1-20261105-232244` 60–100 mph on full 25 s
game-time run.) Paired `render_compare diff` on the 5-car build (`out/before-462` vs
`out/after-462`) confirmed **0 changed (0 drawn differently), 5 unchanged** and 5/5 `upvh
lint: ok`.

**In-game VM verification (`#516`, `#517`, `#522`; confirmed-runtime, 2026-12-16).** Paired
strictly grouped-LOO, matched-`settle_wheels` (`0.000 mm` `p30`/`p599` delta on all 6 cars)
dyno + lifted handbrake (`Space+Right:0.4,None:3.5`) + power-drift recovery
(`Up+Space+Right:0.6,Up+Right:0.6,Up+Left:1.2,Up:5.0`) on VM 1. Both straight-line
(`dyno.analyse()`) and manoeuvre/drift (`dyno.manoeuvre(r, period=an["period"])`) timings use
each run's measured sample period (approximately `1/120 s`, `0.008262..0.008360 s`): vanilla
(`vm1-20261216-132151`); `304` (`{228}`), `306` (`{274, 275}`), `307` (`{173}`)
(`vm1-20261216-151851` before / `vm1-20261216-150943` after); `305` (`{143}`), `308`
(`{252}`), `309` (`∅`) (`vm1-20261216-154643` before / `vm1-20261216-161548` after):

| Car (LOO host, excl) | 0-30 s (van / bef / aft) | 0-60 s | 0-100 s | 60-100 s | top mph | 60-0 m | Drift recovery s (slip area deg s) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `NIS_GTR_12` (240, `{228}`) | 0.92 / 1.07 / 0.78 | 4.12 / 3.42 / 3.10 | 8.52 / 7.86 / 7.46 | 4.40 / 4.44 / 4.36 | 145.5 / 141.4 / 144.0 | 18.3 / 16.8 / 17.2 | 1.77 (7) / — (225) / 3.99 (152) |
| `AUD_TTRS_10` (142, `{143}`) | 1.18 / 1.69 / 1.48 | 3.69 / 4.61 / 4.39 | 8.58 / 12.17 / 11.19 | 4.88 / 7.56 / 6.80 | 129.9* / 111.2* / 119.0 | 20.2 / 18.2 / 19.5 | — (145) / 2.41 (92) / 2.73 (101) |
| `VW_SCIROCCOR_11` (127, `{274,275}`) | 1.38 / 1.38 / 1.31 | 3.75 / 4.42 / 4.55 | 9.26 / 12.54 / 13.07 | 5.51 / 8.12 / 8.52 | 125.7* / 118.0 / 102.0* | 20.4 / 21.0 / 18.8 | 6.51 (24) / 4.31 (122) / — |
| `DOD_CHALLENGERSRT8_09` (172, `{173}`) | 1.35 / 1.55 / 1.55 | 3.82 / 3.94 / 3.95 | 9.31 / 10.38 / 10.35 | 5.49 / 6.44 / 6.40 | 129.4* / 128.7* / 137.9 | 17.6 / 19.5 / 19.0 | 2.64 (69) / 2.50 (77) / 2.75 (99)† |
| `FOR_F350SUPERDUTY_08` (251, `{252}`) | 2.09 / 2.25 / 3.08 | 6.14 / 7.09 / 8.83 | — | — | 95.8* / 94.1 / 92.9 | 25.4 / 24.9 / 25.3 | 3.05 (15) / — (101) / — (159) |
| `PAG_Huayra_12` (232, `∅`) | 1.23 / 1.10 / 1.15 | 2.42 / 2.50 / 2.59 | 5.63 / 7.14 / 7.39 | 3.20 / 4.64 / 4.80 | 145.5* / 145.3 / 140.3* | 15.7 / 15.7 / 15.7 | — (50) / — (285)‡ / — (440) |

(*Run 1 wall-clock 25 s ended before 20 s game time on busy host frames: van TT-RS 17.1 s,
Scirocco 16.0 s, Challenger 19.4 s, F-350 19.9 s, Huayra 15.9 s; bef TT-RS 17.3 s, Challenger
19.4 s; aft Scirocco 13.8 s, Huayra 16.7 s. †Challenger `after` Run 3 in `-150943` entered at
33.7 mph; `-135026` with the identical VO3D entered at 52.0 mph and recovered in `2.75 s`,
slip area `99` at its measured `0.008341 s` period. ‡Huayra `before` Run 3 in `-154643` did
not trigger `r3` manoeuvre threshold; `-133705` with the identical VO3D entered at 49.4 mph
with slip area `285` unrecovered at its measured `0.008282 s` period.)

Key runtime checks and offline `handling_sim` attributions:
- `NIS_GTR_12` (4 changed params: `p1, p2, p355, p509`): `mph@20s` rises `137.8 -> 142.6 mph`
  (`+4.8 mph` toward vanilla `144.7 mph`), `60-100` `4.44 -> 4.36 s` (vanilla `4.40 s`), and
  power-drift recovers in `3.99 s` (vs unrecovered spin before).
- `AUD_TTRS_10` (4 changed params: `p1, p2, p355, p509`, matched settled CoG): `60-100`
  improves `7.56 -> 6.80 s` (`-0.76 s`), `top_mph` `111.2* -> 119.0 mph` (`117.7 mph` at 20 s),
  `60-0` braking `18.2 -> 19.5 m` (closer to vanilla `20.2 m`), and drift recovery stays clean
  (`2.41 -> 2.73 s`). Offline `handling_sim` single-parameter decomposition attributes nearly
  all the high-speed gain to `p509 = H` (`0.0800 -> 0.0600`: `-1.04 s` `60-100`, `+7.59 mph`
  `v20`, `+10.28 mph` `v60`), with `p355 = A` contributing `-0.36 s` `0-60` and `-0.08 s`
  `60-100`.
- `DOD_CHALLENGERSRT8_09` (5 changed params: `p1, p2, p13, p355, p369`): unbinding `p13`
  (`-0.290`) and `p369` (`+0.307`) from `0.22` to `0.5` keeps launch identical (`0-30 1.55 s`,
  `0-60 3.94 -> 3.95 s`), slightly tightens `60-100` (`6.44 -> 6.40 s`) and `60-0` braking
  (`19.5 -> 19.0 m` toward vanilla `17.6 m`), and keeps drift recovery near vanilla (`2.75 s`
  vs `2.64 s`).
- `VW_SCIROCCOR_11` (8 changed params, `{274, 275}` excluded in both): `0-30` drops
  `1.38 -> 1.31 s` and braking tightens `21.0 -> 18.8 m`, while `0-60` / `60-100` nudge
  `4.42 -> 4.55 s` / `8.12 -> 8.52 s` (the underlying FWD slowness vs vanilla `5.51 s`
  was later fixed in `#462` above via `FleetModel.predict_p358`).
- `PAG_Huayra_12` (13 changed params, matched settled CoG): braking matches vanilla exactly
  (`15.7 / 15.7 / 15.7 m`) and lifted handbrake (`r2`) tightens `50.0 -> 37.4 deg` (vanilla
  `44.4 deg`); with CoG settlement held fixed (`0.000 mm` delta, removing an unintended
  `-13.11 mm` CoG drop from an earlier un-settled patch), aggressive power-drift (`r3`)
  remains unrecovered in both `before` and `after`.
- `FOR_F350SUPERDUTY_08` (12 changed params, matched settled CoG; sole lost `60-100`
  completion in combined `handling_sim`): braking (`25.3 m` vs `24.9 m` bef / `25.4 m` van)
  and lifted handbrake (`28.7 deg` vs `31.9 deg` bef / `26.5 deg` van) move toward vanilla,
  while `0-60` slows `7.09 -> 8.83 s` (vanilla `6.14 s`). Offline `handling_sim`
  single-parameter decomposition (`0-60` `6.00 -> 7.48 s`, `+1.48 s`) attributes this primarily
  to the `5h/20y` engine donor shift (`251 -> 288 GMC_Sierra_1998_JackedUp`, `p569 0.50 ->
  0.25`: `+1.08 s` `0-60`, `+21.28 s` `60-100`; partially offset by `p357 5 -> 0`: `-0.36 s`
  `0-60`, `-3.84 s` `60-100`) together with `p355 = A` (`0.0113 -> 0.0179`: `+0.60 s` `0-60`)
  and `p13` (`17.45 -> 18.44`: `+0.04 s` `0-60`, `+4.88 s` `60-100`).

**Per-car calibration (`handling_tune`, #516).** Removed. `AGENTS.md` ("Authored domains")
disallows per-car calibration even in authored domains. `out/cache/handling-tune.json` was
an untracked developer-local file (never shipped to players); of its 9 entries, 5 were on
LOO or outdated hosts, 1 (`FOR_MustangBOSS429_70@193`) had zero diff, 2 (`BMW_M5_12@147`,
`FOR_SVTRaptor_12@251`) nudged `p345` by -0.016 and -0.012 away from held-out-validated rule
W, and `PAG_Huayra_12@232`'s steering issue had already been fixed roster-wide by
`EXE_DEFAULTS` and the 10-year donor rule (Viper ACR steering already matched host 232 on
`p380 = 0.6` and `p390 = 2.5`; the stale entry only changed `p385`, `p387`, `p389`, and
`p391`). `handling_dsf.apply()`, `builder_version.py`, `carstore.py`, `port_batch.py`,
`cli.py` and `handling_tune.py` no longer carry per-car tune overrides.

### Drift and handbrake (offline-checked, confirmed-runtime)

Leave-one-car-out fit over 68 handbrake flicks on 9 vanilla cars + ports predicts rotation
to ~11° (vs 15.5° constant) from `p16/p0`, `p30`, `p32`, longitudinal stiffness (p369)/grip per kg, and
speed. Moving `p369` via a "drift dial" hurt LOO in both the initial check (index error 8.0° vs 5.7°, `p369` 0.72 vs 0.43, pre-#462 dataset) and PR #688's re-check on the current 48-pair set with `#462`/`EXE_DEFAULTS` (7.5° vs 5.9°), so the unused `DRIFT_FIT` dial was removed (`#517`); CoG height (CY) fixes the largest drift-related error instead.

## In-game validation (confirmed-runtime)

Measured with the dyno (`run-series.ps1 -Dyno`, `in-game-tests.md`): standing starts on a
2 km straight (25 s throttle, full brake), 0.3 s steer pulse / 1 s step steer, and 0.4 s
handbrake flicks. Acceleration repeats within 0.01–0.05 s. Vanilla DSF cars run 0–60 mph at
~2/3 of real-world times (370Z 3.3 s, CTS-V 3.6 s, Viper ACR 2.6 s, Gallardo 3.0 s, GT-R
4.2 s), brake 60–0 in 16–19 m (~2 g), and launch traction-limited at 10–12 m/s².

### Same-model and leave-one-out dyno results (rounds 1–3)

- **Same-model host:** Forza 370Z on vanilla 227 with DSF-first (ID 304) matches 227
  identically (0–60 3.30 vs 3.28 s, 0–100 8.98 vs 8.98 s, 1/4 mile 11.98 vs 11.97 s @ 111.2
  mph, 60–0 16.4 vs 16.7 m, steer 33.8 vs 33.3 deg/s, handbrake 82 vs 74 deg), whereas the
  old `--handling forza` mapping was 20% slow to 100 mph (10.74 s).
- **Leave-one-out (LOO) ports** (`DSF_HANDLING_LOO=1`, own model excluded from hosts, donors
  and fits; vanilla / final round-3 DSF-first port, plus round-2 where noted):

| Car (LOO host) | 0–60 s (van / port) | 0–100 s (van / port) | 1/4 mi s (van / port) | 60–0 m (van / port) | Handbrake deg / slip (van ; port) |
| --- | --- | --- | --- | --- | --- |
| 370Z (228 GT-R) | 3.30 / 3.27 | 8.97 / 8.99 | 11.98 / 11.99 | 16.5 / 17.1 | 76 / 20 ; 121 / 79 |
| GT-R (240 RUF CTR3) | 4.03 / 3.50 | 8.47 / 7.61 | 11.89 / 11.51 | 18.8 / 16.9 | 73 / 16 ; 93 / 34 |
| CTS-V (206 XF-R) | 3.58 / 3.86 | 9.94 / 10.58 | 12.38 / 12.58 | 18.4 / 17.4 | 83 / 27 ; 62 / 9 |
| Gallardo (216 Murcielago) | 3.02 / 3.39 | 7.19 / 7.27 | 11.20 / 11.29 | — | 80 / 28 ; 108 / 42 |
| R8 V10 (212 Gallardo) | 3.50 / 4.00 | 8.63 / 8.80 | 11.79 / 12.07 | — | 108 / 46 ; 115 / 41 |
| TT-RS (142 Quattro) | 3.60 / 3.63 | 8.49 / 8.68 | 11.90 / 12.04 | — | 88 / 35 ; 87 / 32 |
| MP4-12C (226 SLR, r2) | 2.61 / 2.56 | 6.83 / 7.10 | 10.94 / 11.05 | 16.5 / 16.4 | — |
| Viper ACR (212, r2) | 2.59 / 2.70 | 7.55 / 7.63 | 11.40 / 11.31 | 17.4 / 15.0 | 78 ; 63 |
| Charger R/T '69 (176) | 4.31 / 4.43 | 12.72 / 14.03 | 13.20 / 13.39 | 19.8 / 18.8 | 36–69 ; 36 / 3 |
| F-350 (251 F-150) | 6.14 / 7.12 | — / 23.0 | 14.91 / 15.52 | 25.4 / 25.5 | 31 / 2 ; 29 / 3 |
| Mito (127 Giulietta) | 3.99 / 4.95 | 11.67 / 15.55 | 12.92 / 13.76 | 19.3 / 19.8 | 67 / 12 ; 85 / 18 |
| Scirocco R (274, van=rally) | 3.72 / 5.09 | 9.24 / 14.97 | 12.21 / 13.73 | 20.1 / 19.9 | 75 / 18 ; 50 / 7 |

Key takeaways from single-group diagnostic swaps across rounds 1–3:

- **DSF-first vs `--handling forza`:** on LOO hosts, `--handling forza` was 8–60% off to
  100 mph and broke GT-R braking (0.2 g, 129 m vs 16.4 m DSF-first).
- **Axle balance (`p345`) governs handbrake rotation and FWD launches:** `FUN_008BD9B0`
  builds a two-way front/rear balance from `p345` + slip (`p353`, `p354` above `p411`),
  speed² (`p510`, `p511`) and yaw rate, rate-limited by `p344`. Across 136 vanilla cars,
  `p345 = 0.9448 - 0.8298 * fw` (`r = -0.93`, residual sd 0.015; rule W, LOO error 0.78 vs
  1.28 host). `p505` follows `fw` too (MAE 0.106 vs 0.168). Handbrake rotation moves ~7° per
  0.01 of `p345` (swapping `344..354` alone moved GT-R handbrake 41 -> 90°; rule W cut
  5-car mean handbrake error from 20° to 15°).
- **Engine inertia (`p355`) and friction (`p358`):** swapping 228's engine dynamics into the
  GT-R port cut 0–30 mph 1.38 -> 0.73 s and 0–100 10.3 -> 7.9 s. Taking `p358` from the
  drivetrain donor (scaled by `p18` ratio) plus rule W brought the FWD Mito 0–60 from 8.7 s
  down to 4.95 s (vanilla 4.0 s).
- **Steer response & class separation:** 0.3 s steer pulse repeats 30–36 deg/s on cars
  (27–28 on trucks) across vanilla and ports; F-350 brakes (25.5 m) and turns (28°) like the
  vanilla trucks. The 1969 Charger's rotation difference (36–50° vs 51–69° vanilla) sits in
  its body/wheelbase/hub geometry rather than any single VO3D group.

### Round 4: lifted handbrake test and closed-loop calibration (`handling_tune.py`)

Throttle-on handbrake flicks scattered 6–21° even on vanilla cars. Lifting throttle after
the flick (`None` steps) at matched entry speeds (`@55` / `@45` mph) reduced vanilla
handbrake scatter to 0–8° (two flicks at ~46 mph: 370Z 52.4°, GT-R 58.6°, CTS-V 48.8°,
Mito 87.9°, Giulietta 51.3°, GT500 45.6°, F-150 33.5°, XF-R 66.5°, CTR3 63.2°, Charger
44.8°; 1 s step steer at 43 mph: 55–61 deg/s on cars, 43 deg/s on F-150).

`src/dsfforza/build/handling_tune.py` (removed in `#516`, since per-car calibration is
disallowed even in authored domains and `out/cache/handling-tune.json` was developer-only)
optionally adjusted `p18` (+-25%) and `p345` (+-0.05)
by secant steps (`d ln 0-60 / d ln p18 = -0.8`, `-7 deg / +0.01 p345`; dead bands 3% / 8°)
into `out/cache/handling-tune.json` (`DSF_HANDLING_NOTUNE=1` ignores). Over 3 iterations on
8 ports (370Z, Boss 429, M5, GT-R, Focus RS500, Raptor, CTS-V, Mito), ports converged within
~5° and ~0.4 s of targets (e.g. Mito 0–60 4.99 -> 4.39 s vs 4.63 target, rotation 74.7 ->
85.1° vs 87.9°).

### Drift recovery: Pagani Huayra

Feedback on round-3 Huayra (host 232 Zonda, steering set from 1997 McLaren F1): unable to
exit a drift. `FUN_008AF860` steers toward `f*input*p298 + (1-f)*(p379*g*input + p380*slip)`
(`f = min(1, |front slip|*p381)`) with slew rate `lerp(p389, p390, min(1, |slip|*p391))`.
Two causes combined: (1) the F1 omits `p390` (engine default 3), which the old generator
wrote as `0` alongside `p391 = 5`, freezing counter-steer above ~11° slip (fixed by
`EXE_DEFAULTS`, below); (2) narrowing the set-donor window from 15 to 10 years (LOO weighted
error 0.641 -> 0.638, steering 0.521 -> 0.492) moved the Huayra to Viper ACR steering
(`p380 = 0.6`, `p390 = 2.5`). In power-drift recovery (`handling_tune recovery`, 0.6 s
handbrake+Right, 0.6 s Right, 1.2 s Left): round-3 Huayra never recovered in 8 s (slip area
445 deg s in 4/4 runs); vanilla Zonda recovered in 2.6–3.7 s (53–76 deg s); 10-year rule +
host steering recovered in 2.7 s (81 deg s).

### Off road

Feedback on `SUB_WRXSTi_11` (host 136 Audi A4): undrivable on sand/dirt.

**Surface physics (confirmed-static, `FUN_008B8110`):** each wheel's surface index
(`wheel +0x3C`) indexes 40 x 32-byte records at `0x00E3755C`: `+0x00` grip (1.0 most; 0.7
on 2, 3, 4, 7; 0.5 on 20; 2.0 on 22; 0 on 17, 28), `+0x10` soft-ground flag (1 on exactly
2, 3, 4, 7), `+0x08` 0..0.25. Three VO3D groups act on it:

- Force limit scaled by `clamp(1 + (grip - 1) * p525, 0, 2)` (default 1; 1.2–1.5 on 5 supercars).
- On soft ground, wheel drive-reaction (`wheel +0x148`, summed by `FUN_008BD170`) is scaled
  by `soft * p526 + (1 - soft)` (default 1; 1.2 on off-road/SUVs/pickups; **0 kills traction**).
- On soft ground with `p519 > 0`, digging force `p519/p521 - p519/(p521 + slip)` along slip
  (scaled by `p520`; defaults 0, 0.5, 8; off-road cars set 50..120, 0.25, 1).

**Cause and fix:** `handling_dsf.value()` treated omitted VO3D parameters as `0` instead of
`FUN_0088AC20`'s defaults, so copying sets from donors that omitted `p520`, `p521`, `p525`,
`p526`, `p381..p384`, `p390`, `p411` explicitly wrote `0` into 20 of 40 test-drive cars
(including `p526 = 0` on Supra, Silvia, WRX, M5 E28, Golf R, and `p390 = 0` on the Huayra).
Using `handling.EXE_DEFAULTS` (all 365 defaults) and `leave_out()` fixed it and improved
48-pair LOO weighted mean 0.638 -> 0.623 (tyres 0.453 -> 0.433, assists 0.481 -> 0.455,
drivetrain 0.461 -> 0.434).

**In game (confirmed-runtime, dirt track `sutro_shortcut_15`, before / after):**

| Car | 0–10 mph s | 0–20 mph s | brake g | dirt turn deg/s |
| --- | --- | --- | --- | --- |
| 136 Audi A4 (vanilla, WRX host) | 0.49 / 0.49 | 1.11 / 1.11 | 1.54 / 0.82 | 46 / 50 |
| 142 Sport Quattro S1 (vanilla) | 0.27 / 0.27 | 0.57 / 0.57 | 2.12 / 1.78 | 99 / 115 |
| 228 GT-R (vanilla) | 0.23 / 0.19 | 0.50 / 0.46 | 1.75 / 1.42 | 83 / 46 |
| 196 Taurus SHO (vanilla; after: `p526 = 0`) | 0.35 / 12.10 | 0.73 / 18.66 | 1.52 / -0.01 | 51 / 0 |
| 6 Subaru WRX STi port | 9.75 / 0.34 | 15.93 / 0.72 | 0.03 / 1.47 | 0 / 62 |
| 15 VW Golf R port (AWD) | 11.05 / 0.26 | 16.77 / 0.61 | 0.00 / 1.40 | 0 / 63 |
| 2 Toyota Supra port (RWD) | 0.00* / 0.50 | 0.01* / — | -0.06 / 1.27 | 0 / 95 |
| 14 BMW M5 E28 port (RWD) | 9.21 / 0.46 | 14.82 / 1.00 | 0.05 / 1.44 | 0 / 68 |
| 33 GT-R / 38 Raptor ports (controls) | 0.22–0.34 / 0.23–0.30 | 0.49–0.72 / 0.53–0.69 | 1.47–1.55 / 1.48 | 38–74 / 37–85 |

(*Supra launch assist spiked speed once then rolled unbraked.) Setting `p526 = 0` alone on
vanilla 196 reproduced the exact failure (0–10 in 12.1 s, 0 braking, 0 turn). After the fix,
all four affected ports launch, brake (~1.3–1.5 g) and turn on dirt like vanilla cars.

### Steering lock

Issue `#54`: `p298` previously came from the steering donor (35–50°), ignoring Forza's
`Data_Car.SteerMaxAngle` (42° on 508/573 roster cars, 36° on 34, 30° on 31 race prototypes).

**How DSF uses `p298` (confirmed-static, `FUN_008AF860`, `FUN_008AF790`, `FUN_008B6F50`):**

- Steer angle (`vehicle +0xBC`, 4096ths of a turn) targets `(1 - (1-f)b)*input*p298 +
  (1-f)b*(p379*g*input + a*slip + ...)`, `b = clamp((v - 1) / p470, 0, 1)` (`p470` 15..26),
  `f = min(1, |front slip|*p381)`, `g = p368/p367 * (p378*p376/(v + p376) + p377)` (no
  `p298`), clamped to `+-p298` at every speed. So `p298` sets low-speed lock/turning circle
  and slide authority; at highway speed (`>= 1 + p470` m/s), speed-sensitive `p379*g`
  dominates (9–11° median, never hitting `p298`).
- `FUN_008AF790` returns `angle / p298` in `-1..1`; the driver rig (`FUN_00574130` ->
  `driver +0x54` -> `FUN_005756E0`) and AI (`FUN_008DC450`, `FUN_008E1F40`) normalize by
  `p298`, so steering wheel/hand rotation stays full-range. `FUN_008AE400` writes
  `input * p298` directly; `FUN_008B2DF0` copies `max(p298, 0.01)` into each tyre record.

**Fix:** `handling.build_vo3d` sets `p298 = Data_Car.SteerMaxAngle` (rule Z in both `RULES`
and `SAME_MODEL_RULES`); steering donors keep `p379..p391, p470` only. All 573 roster cars
change (359: 40->42°, 112: 35->42°, 30: 37->42°, 31: 40->30° +29% turning radius, 31:
40->36°, 10 others; lowest 30° matches vanilla Wrangler). LOO weighted mean moves 0.623 ->
0.627 because Reflections put 40° on 39/48 pairs where Forza has 42°.

**In game (confirmed-runtime, 40 -> 30° race prototypes; clearance in `wheels.md`):**

| Car | Turning circle radius (m) | Full lock ~34 mph (deg/s, g) | 1 s step steer 47–50 mph (deg/s, g) |
| --- | --- | --- | --- |
| `ACU_66_ARX02a_09` | — / 5.05 | — | 54.1, 1.95 / 54.2, 2.02 |
| `AST_007_AMRLola_09` | 3.48 / — | — / 75.0, 2.06 | 54.0, 2.27 / 53.3, 2.25 |
| `BMW_15_LMR_99` | 3.35 / 4.56 (+36%) | 77.9, 1.90 / 79.9, 1.99 | 55.9, 2.23 / 55.0, 2.29 |

Low-speed turning circle matches `wheelbase / tan(lock)` (3.34 vs 4.85 m on LMR), while
34–50 mph cornering stays grip-limited and unchanged.

### Remaining gaps

1. Handbrake rotation: sensitive to `p345` (~7° per 0.01); uncalibrated rule W leaves ~15°
   mean error (370Z over-rotates, CTS-V under-rotates); 1969 Charger rotation sits partly in
   body geometry.
2. Peak torque `p18` (rule TP): 6% median, 10% 75th-percentile LOO error.
3. Scirocco R (`VW_SciroccoR_11`) on road family host `274` vs vanilla rally Scirocco (`275`):
   `#462` closes almost all of the 60–100 mph gap (`p358 0.00996 -> 0.00580`, model `9.56 ->
   6.04 s` vs vanilla `5.44 s`), with ~0.6 s remaining from `274`'s lower `p160` / rally
   `275`'s slightly higher `p18`.

## Legacy Forza mapping (`port_car --handling forza`, `dsff handling build`)

Starts from the host's VO3D and overrides only directly derived / pair-fitted values (mass
`0`; mass-scaled `1, 2, 13, 355..359, 367..369`; box inertia `15..17` x 2.30/2.36/2.70;
`p18 = exp(3.2354) * Nm^0.1211 * kW^0.4497` (`TORQUE_POWER_FIT`, shared with `handling_dsf`,
replacing retired `TORQUE_FIT` `14.735 * Nm^0.621` in `#516`); `p42` redline; `p522..524`
curve; `p360/361`; `p160 = min(50.83 + 0.477*mph, 160)`; compressed gears `275..282`; `p371`
split; `p392` wheelbase; `p298` `SteerMaxAngle`; `p32` CoG z; optional `--scale-cameras`).
In-sample 48-pair median errors: mass 3.1%, inertia 4.7–9.0%, `p18` 5.7% (was 7.5% under
`TORQUE_FIT`), redline 1.7%, `p160` 3.8%, tyre radius 2.2%, CoG z 0.058 m (worst cases:
Volt, F-350, Q7). `p40` (idle) stays host's (650).

## Blind VO3D parameters decoded (`Driver.exe` 1.04, #903)

Static RE of all 67 previously blind VO3D parameters (`p14`, `p38`, `p39`, `p138`, `p310`,
`p313`, `p349..p351`, `p375`, `p410`, `p433..p435`, `p438`, `p443`, `p451..p456`, `p458`,
`p492`, `p493`, `p502..p504`, `p512`, `p513`, `p527`, `p528`, `p532`, `p540`, `p542`,
`p546`, `p547`, `p561`, `p571..p595`, `p598`, `p600`, `p601`, `p604`), plus `p599`
(confirmed-static, 2026-12-25).

**Full-binary displacement scan and indexed-getter check:** VO3D values sit at
`spec + 0x2C70 + 4 * id` (`block + 0x2960 + 4 * id`, where `block = spec + 0x310`; note
that `0x2C70 - 0x2960 = 0x310 = 196 * 4`, so raw displacement hits must check the struct
base to avoid `id` vs `id - 196` overlap). The three indexed parameter getters
(`0x008AB450`, `0x008AB4B0`, `0x008AB510`) are called **only** by the debug `$VEdit$GETP`
command (`FUN_00626DA0`), so no gameplay code reads VO3D parameters indirectly by index.
Scanning all of `.text` in `Driver.exe` 1.04 and decompiling every caller accounts for all
67 IDs:

### 1. Statically unread / dead (4 IDs — stripped from emitted VO3Ds)

`p310` (`spec+0x3148`, def `0`, vanilla `2/150 = 35`), `p313` (`spec+0x3154`, def `-0.06`,
`126/150`), `p410` (`spec+0x32D8`, def `1`, `131/150`), and `p513` (`spec+0x3474`, def
`2000`, `18/150`) are written by `FUN_0088AC20` / `FUN_0088BD60` and have zero gameplay
readers in `.text` (apparent hits in `FUN_008BA900` and `FUN_008BE410` are `block +
0x2960 + 4 * 506` and `block + 0x2960 + 4 * 509`). `vo3d.DEAD_PIDS` lists them; `handling.py`
and `handling_dsf.py` strip them from emitted VO3Ds (`671` `p410`, `663` `p313`, `45` `p513`,
`13` `p310` across 723 FH1/FM4 ports).

### 2. Decodable from Forza or universal constant (5 IDs — derived directly)

| ID | Name | Offset (`Driver.exe`) | Default (vanilla n) | Engine maths & source |
| ---: | --- | --- | --- | --- |
| 512 | `engine_torque_rock_angle` | `block+0x3160` (`spec+0x3470`) | `0` (`23/150`) | `FUN_008BEE70`: whenever grounded wheel count `*(vehicle+0xDB0) != 0` (`0x008BC2BF`), applies engine-torque reaction along `(sin p512, 0, -cos p512)`: `0` = longitudinal engine roll about Z, `-pi/2` = transverse engine pitch about X. Derived from Forza `Data_Drivetrain.EngineMountingDirection` (`1 -> 0.0`, `2 -> -pi/2`; `0` is an unpopulated default in Forza DB so keeps host). Matches **48/48 (100%)** vanilla/Forza pairs (`26` emd=1 -> `0`, `7` emd=2 -> `-pi/2`, `15` emd=0). Flips mismatched orientation on **51/723** ports. |
| 591, 592, 593 | `susp_rear_arm_length`, `susp_rear_camber_gain`, `susp_rear_camber_rest_y` | `spec+0x35AC..35B4` -> `FUN_0088F630` -> `spec+0x491C/4924/492C` | `0, 0, 0` (`83, 141, 63 / 150`) | `FUN_00873B00`: visual rear wheel camber. When `p592 < 0`, **solid/live rear axle** (`atan2((y_this - y_opp - p593) * side, 2 * |hub_x|)`); when `p592 >= 0`, **IRS** (`(y_this - p593) * p592 * side`), rotated about arm `p591 * side` (`((cos c - 1) * arm * side, sin c * arm * side, 0)`). On `74/74` vanilla solid-axle vehicles, `p592 = -1.0` and `p593 = 0.0` (`58` also have `p591 = 0.0`; `16` muscle cars/vans have `p591 = 1.0` or `2.0`). Forza `List_SpringDamperPhysics.SuspensionPhysicsTypeID == 1` (`SOLID`) or `CamberChangeRatioCompression == 0.0` matches **7/7** solid-axle pairs (0 false positives across all `855` FH1+FM4 rows; catches 5 extra live-axle cars where Turn 10 left `TypeID = 0` with zero bump camber: `PON_FirebirdTransAm_77`, `CHR_Cuda426_71`, `DOD_Durango_99`, `KEN_T440_12`, `GMC_Syclone_92`). Overrides IRS hosts (`p592 >= 0`) -> `(0.0, -1.0, 0.0)`. |
| 595 | `wheel_lateral_flex_scale` | `spec+0x35BC` | `0` (**`150/150` = `0.5`**) | `FUN_00873B00` (`0x00874160`): shifts rendered wheel X by `*(param_3 + 0xA0 + wheel*4) * p595`. Every vanilla vehicle sets `0.5`; `vo3d.WHEEL_LATERAL_FLEX_SCALE = 0.5` writes it explicitly. |
| 503 | `engine_fire_damage_threshold` | `spec+0x344C` | `0.75` (**`145/147` powered = `0.9`**) | `FUN_00885E80`: vehicle damage threshold for engine critical/fire ramp (`135/137` four-wheel cars, `48/48` pairs = `0.9`; `1.0` only on unpowered trailers; `183 Fiat 500` omits -> `0.75`). `vo3d.ENGINE_FIRE_DAMAGE_THRESHOLD = 0.9` writes it on unrelated hosts and host-free synthesis. |
| 561 | `camera_head_speed_curve` | `spec+0x3534` | `-1` (**`142/150` = `0.0`**) | `FUN_005B6660`: cockpit speed-effect curve blend (`-1` ease-out, `0` linear, `+1` ease-in; `132/137` four-wheel cars, `46/48` pairs = `0.0`; `214`/`216` set `+1.0`, while Desanne `266..268`, `277` and 2 trailers omit -> `-1.0`). `vo3d.CAMERA_HEAD_SPEED_CURVE = 0.0` writes it on unrelated hosts and host-free synthesis. |
| 599 | `camera_chase_pivot_y` | `spec+0x35CC` | `0` (`131/150` exact `= p30`) | `FUN_005B0400` (`0x005B04B3..0x005B0552`) transforms `(0, p599, p598)` by the vehicle matrix and adds it to the vehicle position, cancelling `FUN_008902C0`'s `(0, -p30, -p32)` hierarchy CoG shift (`141/150` within `0.05 m`, 48-pair MAE `0.011 m` vs `0.168 m` host). Now written unconditionally (`p599 = p30`) whenever `p30` is set (fixing hosts omitting `p599` such as `211` Diablo and `266` Desanne). |
| 452, 455 | `camera_head_rear_y`, `camera_head_rear_look_y` | `spec+0x3380`, `spec+0x338C` | `0.8`, `0` (`r = 0.984 / 0.886` with `p431 / p434`) | `FUN_005B6420` (`0x005B6420..0x005B6659`) shifts the vehicle matrix by `spec+0x35F0` into model space and passes eye `(p451, p452, p453)` and target `(p454, p455, p456)` to `FUN_005B5F80` in the exact same coordinate frame and negated-Z sign as `p430..p435`. Aligning `p452 = p431` and `p455 = p434` (zero fitted constants; `vehicle_cameras.cockpit_rear_vertical_from_head`) cuts 48-pair MAE from `0.173 / 0.193 m` (LOO host) and `0.153 / 0.204 m` (template `266`) to **`0.044 / 0.072 m`**. |

### 3. Single-host / non-car donor quirks (21 IDs — reset to `FUN_0088AC20` defaults on unrelated hosts)

`vo3d.DONOR_QUIRK_PIDS = {187, 305, 438, 443, 451, 454, 456, 469, 540, 544, 550..554, 568,
594, 597, 600, 601, 606}`. Every one sits at `FUN_0088AC20`'s default on `>= 134/137`
four-wheel vanilla cars (`>= 142/150` total; except `p594` on 11 non-cars/vintage). On
unrelated hosts (`not (same_model or family)`), `handling_dsf.py` restores `FUN_0088AC20`'s
default and omits the entry from the VO3D so donor-specific quirks never leak onto other cars:

| ID | Name | Offset | Default | Vanilla override(s) | Reader(s) & 720-car roster impact |
| ---: | --- | --- | ---: | --- | --- |
| 187 | `reverse_speed_limit` | `block+0x2C4C` | `50` | `1/150` (`160 Chevelle = 30`) | `FUN_008B2DF0` (`p187 * 0.6705 m/s`). Fixed on **3/720** ports. |
| 305 | `camera1_z` | `spec+0x3134` | `-2.0` m | `4/150` (`217 Stratos = -1` + 3 non-cars) | `FUN_0088E230` chase target Z. Fixed on **2/720** ports. |
| 438 | `camera_head_roll_smooth` | `spec+0x3348` | `0.05` | `1/150` (`226 SLR = 1`) | `FUN_005B62E0`, `FUN_005B77E0`, `FUN_005B8350` cockpit horizon-roll smoothing. Fixed on **8/723** ports. |
| 443 | `camera_head_roll_track` | `spec+0x335C` | `0.8` | `1/150` (`226 SLR = 1`) | `FUN_005B67A0` cockpit body-roll tracking multiplier. Fixed on **8/723** ports. |
| 451, 454 | `camera_head_rear_x`, `_look_x` | `spec+0x337C`, `3388` | `0.0` m | `4/150` (`224 McLaren F1 = -0.32/-0.2` + 3 vans) | `FUN_005B6420` cockpit look-back X. Fixed on **5/720** ports. |
| 456 | `camera_head_rear_look_z` | `spec+0x3390` | `10.0` m | `8/150` (`167 Bus = 20`, `257 Beetle = 7` + 6 non-cars) | `FUN_005B6420` cockpit look-back target -Z. Fixed on **1/720** ports. |
| 469 | `p469` | `spec+0x33C4` | `100000` | `1/150` (`240 CTR3 = 56000`) | `FUN_0088D620` suspension clamp. Fixed on **13/720** ports. |
| 540 | `camera_head_max_fov` | `spec+0x34E0` | `100` deg | `1/150` (`189 Ford GT = 90`) | `FUN_005B77E0`, `FUN_005B8350` cockpit FOV at top speed (lerped from `p436`). Fixed on **8/723** ports. |
| 544 | `p544` | `spec+0x34F0` | `85` | `2/150` (`167 Bus = 60` + 1 non-car) | Rare bus override. `0/720` unrelated ports. |
| 550..554 | `camera7/8` | `spec+0x3508..3518` | `4.5, 14, 0, 1, -5` | `1..4/150` (`156 C10`, `287 TowTruck` + trailers/rigs) | `FUN_0088DF80`/`88E230`. `0/720` unrelated ports. |
| 568 | `p568` | `spec+0x3550` | `1.0` | `1/150` (`287 TowTruck = 0.75`) | `FUN_008AF6A0`. `0/720` unrelated ports. |
| 594 | `enable_tyre_smoke` | `spec+0x35B8` -> `spec+0x4930` | `1` (bool) | `11/150` (`0` on trailers, rigs, buggies, `154 Blazer`, `183 Abarth`, `257 Beetle`) | `FUN_0088F630` -> `FUN_00877720` (`0x00877790`): gates tyre smoke/skid emitters `0xb`/`0xc`. Restored on **3/723** ports. |
| 597 | `p597` | `spec+0x35C4` | `1.0` | `2/150` (`129 Spider = -1`, `217 Stratos = -1`) | `FUN_008B2370` engine audio wheel-slip throttle scale (inverted `-1`). Fixed on **17/720** ports. |
| 600 | `camera_chase_speed_pullback_z` | `spec+0x35D0` | `1.0` m | `1/150` (`194 GT500 = 0.5`) | `FUN_005B0A90` (`0x005B2C7D`): chase camera Z pullback at speed. `0/720` unrelated ports. |
| 601 | `camera_chase_speed_pivot_z` | `spec+0x35D4` | `1.5` m | `5/150` (`212 Gallardo = 0`, `217 Stratos = 0` + 3 trailers) | `FUN_005B0A90` chase speed-sensitive pivot Z. Fixed on **5/720** ports. |
| 606 | `p606` | `spec+0x35E8` | `0.0` mph | `1/150` (`215 Miura = 15`) | `FUN_00891670` speedometer minimum mph. Fixed on **2/720** ports. |

### 4. Dangling wing-mirror pendulums (12 IDs — host-kept, no Forza source)

`FUN_00874B00` reads `p571..p582` (`spec+0x355C..0x3588`) and configures the two dangling
part slots at `vehicle + 0xCFC` via `FUN_0086DF80` (with spring integration in `FUN_0086E1B0`
and box clamping in `FUN_0086E2A0` / `FUN_0086DF40`):

- **Role `0x28` (40, left wing mirror, `+X` on `142/142` vanilla):** `p571..p573` = pendulum
  swing clamp half-extents `(x, y, z)` m (defaults `0.1, 0.05, 0.2`); `p574..p576` = rest
  arm offset `(x, y, z)` m from UPVH mirror pivot (defaults `0.15, 0.05, -0.075`).
- **Role `0x29` (41, right wing mirror, `-X` on `133/133` vanilla):** `p577..p579` = swing
  clamp half-extents `(x, y, z)` m (defaults `0.05, 0.25, 0.3`); `p580..p582` = rest arm
  offset `(x, y, z)` m (defaults `-0.15, 0.05, -0.075`).

### 5. Visual wheel kinematics & dually skidmarks (7 IDs — host-kept / future host-free)

- `p585..p587` (`spec+0x3594..359C` -> `FUN_0088F630` -> `spec+0x4904/4908/4910` ->
  `FUN_00873B00`, `FUN_00874700`): visual steering `wheel_kingpin_offset` (scrub X, m, def
  `0`), `wheel_kingpin_inclination` (`-p586`, axis X tilt, def `0.1`), `wheel_caster`
  (`-p587`, axis Z tilt, def `0.1`).
- `p588..p590` (`spec+0x35A0..35A8` -> `spec+0x4918/4920/4928` -> `FUN_00873B00`,
  `FUN_00874700`): front visual camber `susp_front_arm_length`, `susp_front_camber_gain`
  (`<0` solid front axle on 29 trucks/SUVs/buses), `susp_front_camber_rest_y`.
- `p604` (`dual_rear_tyres`, bool, `spec+0x35E0`, def `0`, `19/150` dually trucks/buses/trailers
  `= 1`): `FUN_0086D9F0` draws twin side-by-side skidmarks on rear axles (`wheels[1, 3..7]`).
  On the roster, only `BUS_TOUR_12` and `KEN_T440_12` inherit `1` (both genuine duallies).

### 6. Camera parameters (18 IDs + `p599` — added to `NOT_HANDLING`)

All 22 decoded camera parameters (including quirks `438/443/540/600` above) are excluded
from `handling_dsf.NOT_HANDLING` so handling rules never treat them as physics parameters:

- **Cockpit (`0x14`):** `p433..p435` (`spec+0x3334..333C`, `FUN_005B62E0`/`5B77E0`: look-at
  `(eye.x + p433, p434, eye.z + p435)`, already written by `convert/cockpit/hierarchy.py`);
  `p451..p453` & `p454..p456` (`spec+0x337C..3390`, `FUN_005B6420`: look-back camera pos and
  target); `p458` (`spec+0x3398`, `FUN_005B7EE0` & `FUN_007E3590`: look-right max yaw deg);
  `p542` (`spec+0x34E8`, `FUN_005B8350`: speed-forward Z shift); `p561` (`spec+0x3534`,
  `FUN_005B6660`: speed-effect curve blend `-1..1`); `p583` (`spec+0x358C`, `FUN_005B7EE0`:
  look-left Z shift); `p584` (`spec+0x3590`, `FUN_005B7EE0`: look-left max yaw deg).
- **Bonnet (`0x18`):** `p546, p547` (`spec+0x34F8/34FC`, `FUN_005CCEA0`: bonnet look-back
  rear-view camera Y, Z, alongside `p545` X).
- **Chase (`0x11`):** `p598, p599` (`spec+0x35C8/35CC`, `FUN_005B0400`/`5B0A90`: chase
  camera pivot Z, Y — explains statically why vanilla sets `p599 == p30` to cancel the
  `-p30` hierarchy CoG shift); `p601` (`spec+0x35D4`, `FUN_005B0A90`: chase speed-sensitive
  pivot Z shift).

### 7. Damage and crush parameters (8 IDs — host-tied until PDL/crush `s12` is host-free)

`p38, p39` (`block+0x29F8/29FC`, `FUN_0087F730`/`87F9C0`/`874700`: front/rear crush falloff
zone lengths), `p492, p493` (`block+0x3110/3114`, `FUN_0087F730`/`8831F0`/`873B00`/`5B51C0`:
front/rear max crush displacement), `p138` (`block+0x2B88`, `FUN_008858F0`: per-panel impact
damage propagation radius multiplier), `p502` (`spec+0x3448`, `FUN_008BF7B0`/`874EA0`:
damaged front-wheel steer/toe deflection), `p503` (`spec+0x344C`, `FUN_00885E80`: vehicle
damage threshold for engine critical/fire ramp), and `p504` (`spec+0x3450`, `FUN_008858F0` ->
`FUN_00885050` -> `FUN_0089DCF0`: caps role-37 front structure damage before panel loss).

### 8. Authored handling physics (8 IDs — unchanged without held-out 48-pair validation)

Per `AGENTS.md` ("Authored domains"), these handling feel parameters stay host/medoid-driven
until a held-out 48-pair study justifies replacing them: `p14` (`angular_damping`,
`block+0x2998`, `FUN_008BE990`: `-p14 * I / p26 * omega`), `p349` (`balance_handbrake_shift`),
`p350` (`balance_reverse_shift`), `p351` (`balance_steer_yaw_shift`, already in
`FEEL_GROUPS["assists"]`), `p375` (`drift_grip_boost`, already in `FEEL_GROUPS["assists"]`,
all four in `FUN_008BD9B0`), `p527, p528` (`roll_center_front_y`, `roll_center_rear_y`,
`block+0x319C/31A0`, `FUN_008BD170`: vertical offset of front/rear tyre force application),
and `p532` (`air_stabilize_gain`, `block+0x31B0`, `FUN_008BE410`: airborne pitch/roll
attitude stabilization).

**Roster impact (`720` convertible FH1/FM4 + 16 DLC cars):** `p452/p455` cockpit look-back
vertical alignment updates `605/643` cars; stale upper gear slots above `p282` stripped on
`231` cars; `p597`: 17, `p469`: 13, `p561`: 5, `p451/p454`: 5, `p601`: 5, `p599` on hosts
omitting it: 3, `p187`: 3, `p305`: 2, `p606`: 2, `p456`: 1, `p503`: 1 (on top of PR #1098's
dead-ID stripping and `p512`/`p591..593`/`p438`/`p443`/`p540`/`p594` fixes).

## Host-free VO3D synthesis (`handling_dsf.synthesize_vo3d`, #903)

Full audit of all **192 distinct VO3D parameter IDs** across the 150 vanilla vehicles in
`dngvehicles.sp` (137 four-wheel cars with `vehicleStats`) and exact disassembly of
`FUN_005B6420`, `FUN_005CCEA0`, `FUN_005B0400`, `FUN_00874B00`/`0086DF80`, and `FUN_0087F730`
(confirmed-static, 2026-12-25):

### Decodable vs authored classification of remaining host-copied parameters

- **Wing-mirror pendulums (`p571..p582`, `FUN_00874B00` -> `FUN_0086DF80`):** `FUN_00874B00`
  sets `mat.pos = M_pos` (the UPVH mirror position at `spec+0x4880 + idx*0x10`) and
  `target = M_pos + arm_vec`, and `FUN_0086DF80` normalizes `target - mat.pos = arm_vec` into
  unit direction (`+0xD0..+0xD8`) and pendulum length `|arm_vec|` (`+0xDC`). Across 142
  vanilla vehicles with role-40 mirrors, `p574/p580` (`arm_x` = `±0.25` on 73/69 cars,
  `±0.15` default on 44/48) does not correlate with mirror mesh width (`r = +0.023`) or
  centroid offset (`r = +0.088`); `p575/p581` = `+0.05` default on 126/125 of 137 cars
  (negative only on top-bracket bus/truck mirrors, `r = +0.785` with `cy - pivot_y`). No
  Forza database field describes dangling wire limits (`p571..573`, `p577..579`). Kept as a
  coherent 12-parameter medoid tuple in `synthesize_vo3d` (48-pair MAE `0.036 m` vs `0.046 m`
  single host and `0.045 m` template `266`).
- **Visual wheel kinematics (`p585..p593`, `p604`):** Forza `List_SpringDamperPhysics` sets
  `SteerRotAxisTireOffsetX = 0.1` and `Caster = 5.0` on **100%** of FH1 (`176/176`) and FM4
  (`679/679`) stock cars, and `FrontSpringDamperPhysicsID.SuspensionPhysicsTypeID = 0` on
  100% (`CamberChangeRatioCompression = 0.0` on only 2 front axles: `JEE_Wrangler_12` and
  `POR_550ASpyder_56`); `TirePivotX` has `r = +0.047` vs `p588` on the 48 pairs. Rear
  `SuspensionPhysicsTypeID == 1` or `CamberChangeRatioCompression == 0.0` matches **47/48**
  pairs (48/48 physically: sole mismatch `SHE_COBRA427_65` has real-life IRS) and sets
  `(0, -1, 0)`. Front (`p585..590`) and non-solid rear (`p591..593`) stay coherent catalog
  medoid tuples in `synthesize_vo3d` (48-pair MAE `0.070 / 0.150` vs `0.088 / 0.207` single
  host and `0.090 / 0.707` template `266`, where `266` is solid-axle `p592 = -1`). `p604`
  (`dual_rear_tyres`) has no Forza DB flag and is copied only when the catalog reference is a
  dually (`BUS_TOUR_12`, `KEN_T440_12`).
- **Cameras (`p301..p601`):**
  - `FUN_005CCEA0` (`0x005CCEA0..0x005CD051`) adds `BONNET_LIFT = 0.30 m` (`0x00DD6868`) to
    both `p536` and `p546`, proving `p545..p547` share the exact ground-relative coordinate
    frame of `p535..p537` (`vehicle_cameras.bonnet_rear_camera` / `bonnet_rear_params`).
  - `FUN_005B6420` (`0x005B6420..0x005B6659`) shares the model-space coordinate frame and
    negated-Z convention of `p430..p435` (`vehicle_cameras.cockpit_rear_camera` /
    `cockpit_rear_params`), giving zero-fit vertical alignment `p452 = p431, p455 = p434`
    (48-pair MAE `0.044 / 0.072 m` vs `0.173 / 0.193 m` LOO host).
  - `FUN_005B0400` (`0x005B04B3..0x005B0552`) adds `(0, p599, p598)` in vehicle space, giving
    exact `p599 = p30` (48-pair MAE `0.011 m` vs `0.168 m` LOO host).
  - Chase framing (`p301, p302, p304`), `p598`, cockpit look-back (`p452/453/455`, with
    `p452/p455` overridden by `cockpit_rear_vertical_from_head` whenever `p431` is present),
    cockpit look (`p458/542/583/584`), bonnet camera fallback (`p535/536/537`, overridden by
    Forza `glassF` windscreen placement when present), and bonnet rear (`p546/547`) have
    no `Driver.exe` formula; in `synthesize_vo3d` they come from 5-neighbor catalog medoids
    (zero fitted constants; beats template `266` by 2–3x and beats single donor `order[0]` on
    chase pos `0.132 vs 0.141`, `p598 0.066 vs 0.072`, `p453 0.239 vs 0.268`, bonnet rear
    `0.148 vs 0.173`).
- **Damage / crush (`p38..p39`, `p138`, `p492..p493`, `p502..p504`):** `FUN_0087F730`
  (`0x0087F77C..0x0087F9B5`) applies linear front crush `u = 1 - (0.5*L - z) / p38` (up to
  `-p492` m along Z, where `L = *(spec + 0x48E4)`) and linear rear crush
  `u = 1 - (z + 0.5*L) / p39` (up to `+p493` m). Across 137 cars, `p38` correlates only
  moderately with length (`r = +0.532`) and `p492` not at all (`r = -0.075`). `p503 = 0.9`
  is universal on powered cars (`145/147`); `p38/39/492/493` and `p138/502/504` stay coherent
  5-neighbor catalog medoids in `synthesize_vo3d` (`0.215 / 0.251` MAE vs `0.253 / 0.304`
  single donor and `0.243 / 0.552` template `266`).

### Held-out 48-pair LOO validation of decoupling VO3D handling from the UPVH host

`handling_dsf.synthesize_vo3d()` builds a complete VO3D starting from `FUN_0088AC20` defaults
(`{}`) with **zero bytes copied from any UPVH template VO3D** (taking the car's own `hub_y`
and `axle_mid` and using the offline vanilla fleet catalog solely as a handling/visual
reference database). Tested leave-one-model-out across all 48 vanilla/Forza pairs over the
106 pure handling parameters (`NOT_HANDLING` excluding cameras, cockpit, dead IDs, mirrors,
visual wheel kinematics, and damage/crush):

| Variant | Handling W-MAD mean / med | `handling_sim` `60-100` med / mean [n] | `v20` mph | `v60` mph | Notes |
| --- | ---: | --- | ---: | ---: | --- |
| `current_host` (`apply()` on LOO host `order[0]`) | 0.5938 / 0.5371 | 0.1061 / 0.1386 [46/47] | 4.79 | 4.78 | Reads per-car host VO3D |
| `naive_266` (`apply()` on template `266` Desanne) | 0.5951* / 0.5296* | 0.114 / 0.173 [47/47] | 5.57 | 5.72 | Fails `60-100` (+25%) & cameras (`p302` 0.89 m MAE) |
| `pure_spec_dims` (no `host_select`, `Specs+dims` kNN) | 0.6253 / 0.5867 | 0.121 / 0.190 [47/47] | 5.64 | 5.87 | Loses body/aero class matching |
| `synth_host_misc` (from `{}`, catalog anchor misc) | 0.5741 / 0.5303 | 0.1061 / 0.1387 [46/47] | 4.78 | 4.79 | Drops stale `p281` + quirks; 46/48 sim identical |
| **`synthesize_vo3d` (from `{}`, 5-nb median misc)** | **0.5681 / 0.5203** | **0.1061 / 0.1375** [46/47] | **4.79** | **4.79** | **Zero UPVH template dependency; beats host** |

(*`naive_266` W-MAD scored on 138 pids before visual/damage separation; non-handling MAE on
`266` degrades severely: `p302` `0.891 m`, `p547` `0.705 m`, `p591..593` `0.707`, `p502..504`
`0.552`.) Across all **720 convertible FH1 + FM4 + 16 DLC** cars, `synthesize_vo3d()` builds
`720/720` valid VO3Ds (`0` NaN/non-positive/mismatch anomalies, `99..124` median `112`
overrides per car).

## Confidence and open items

- **Confidence:** High on VO3D layout/defaults, mass, inertia, CoG, gearbox, wheel radius,
  rpm, torque curve, `p160`, drive split, wheelbase, and straight-line physics (`handling_sim.py`).
  Medium on feel-set selection and torque/handbrake scaling. Low on unread/individual
  steering and assist terms (copied as whole sets).
- **Open:** (1) `FUN_0086C3A0` VO3D map key confirmation; (2) loose `Vehicles\Configs\vehicNNN.VO3`
  fallback; (3) adding tyre grip limit, launch assist (`FUN_008BCBB0`) and shift torque test
  (`FUN_008C2F00`) to `handling_sim.py`, plus reading the body integrator behind `FUN_008C4840`;
  (4) remaining handbrake rotation and FWD hatch gaps above.

## Appendix: every parameter seen in vanilla VO3D or named here

Default is the value `FUN_0088AC20` writes. Type comes from `0x00F3E450`
(f float, b bool). Readers come from the displacement scan over
`0x0086xxxx..0x008Fxxxx`; a few may be false positives from other structs.

| ID | Name | Vanilla n | Vanilla min / median / max | Default | Type | Readers (FUN_00...) |
| ---: | --- | ---: | --- | ---: | --- | --- |
| 0 | mass | 145 | 550 / 1800 / 1.8e+04 | 1700 | f | 88D750, 88D9A0, 88F550, 89C330, 8AE650, 8AF6A0, 8B2DF0, 8B8110, 8BCAF0, 8D0E50, 8D93A0, 8D98E0, 8DECD0, 8E1F40, 8E9ED0 |
| 1 | spring_rate | 150 | 600 / 2650 / 2.2e+04 | 1000 | f | 88D620, 88D750, 88F550, 8BA900 |
| 2 | damper_rate | 150 | 500 / 3000 / 1.8e+04 | 770 | f | 8BA900 |
| 3 | suspension_travel | 134 | 0.18 / 0.28 / 0.6 | 0.3 | f | 88D620, 8AE9A0, 8B1A20, 8B2370, 8B9C40, 8BA900, 8BF3E0 |
| 4 | suspension_min | 28 | 0.02 / 0.05 / 0.08 | 0 | f | 88D620, 88D750, 88F550, 8B7E40, 8B8110, 8B9C40, 8BA900, 8BC190, 8BD170 |
| 13 | rolling_resistance | 147 | 2 / 10 / 40 | 15 | f | 88D9A0, 8B2DF0, 8BA760, 8BEE70, 8E1F40 |
| 14 | angular_damping | 30 | 0 / 0 / 5e-05 | 0.005 | f | 8BE990 |
| 15 | inertia_x | 149 | 1273 / 8530 / 7.848e+05 | 6200 | f | 89C330, 8AE650, 8B14F0 |
| 16 | inertia_y | 149 | 1378 / 1.003e+04 / 7.902e+05 | 1.25e+04 | f | 89C330, 8AE650, 8B14F0, 8B2DF0, 8DECD0 |
| 17 | inertia_z | 149 | 356.2 / 2101 / 8e+04 | 3200 | f | 89C330, 8AE650, 8B14F0 |
| 18 | engine_peak_torque | 144 | 0 / 700 / 4050 | 500 | f | 8C2420 |
| 24 | launch_speed_limit | 150 | 1.875 / 5 / 6 | 10 | f | 8BCBB0 |
| 25 | ride_offset | 67 | -0.13 / -0.02 / 0.1 | 0 | f | 88CFE0, 88D620, 8A7D10, 8D1380, 8D88E0 |
| 26 | inertia_scale | 0 |  | 1 | f | 8AE650, 8B14F0, 8BE410, 8BE990 |
| 30 | cog_y | 135 | -0.5 / -0.1 / 0.9 | 0.2 | f | 8902C0 |
| 32 | cog_z | 137 | -0.4 / 0.1 / 0.8 | 0 | f | 8902C0 |
| 38 | front_crush_zone_length | 147 | 0.5 / 1.39 / 4 | 0 | f | 874700, 87F730, 87F9C0 |
| 39 | rear_crush_zone_length | 50 | 0.1 / 1 / 2.03 | 0 | f | 874700, 87F730, 87F9C0 |
| 40 | idle_rpm | 150 | 1 / 650 / 2211 | 2383 | f | 881DD0, 891670, 8B2370, 8C2420 |
| 42 | redline_rpm | 150 | 2000 / 6500 / 1e+04 | 1.3e+04 | f | 881DD0, 88D9A0, 891670, 8B2370, 8C2420 |
| 138 | damage_radius_scale | 32 | 0.75 / 1.5 / 1.5 | 1 | f | 8858F0 |
| 140 | gravity | 0 |  | -17 | f | 88D750, 88F550, 8AF6A0, 8B2DF0, 8BCAF0, 8BEE70 |
| 141 | gravity_air | 0 |  | -17 | f | 8BCAF0, 8BE410, 8CFAF0 |
| 160 | top_speed_limit | 143 | 79.89 / 122.2 / 169.8 | 160 | f | 8700F0, 88D9A0, 8B2DF0, 8BC4D0, 8BD9B0, 8CFAD0 |
| 166 | launch_throttle | 6 | 0.7 / 0.7 / 0.95 | 0.9 | f | 8AF740, 8BCBB0 |
| 183 | upshift_fraction | 140 | 0.85 / 0.95 / 0.99 | 0.9 | f | 8C2420 |
| 184 | shift_fraction_b | 147 | 0.75 / 0.85 / 0.85 | 0.7 | f | 8C2420 |
| 185 | shift_fraction_c | 25 | 0.75 / 0.8 / 0.8 | 0.85 | f | 8C2420 |
| 186 | shift_fraction_d | 98 | 0.85 / 0.99 / 0.99 | 0.95 | f | 8C2420 |
| 187 | reverse_speed_limit | 1 | 30 / 30 / 30 | 50 | f | 8B2DF0 |
| 188 | suspension_droop_max | 149 | 0.03 / 0.08 / 1.5 | 0.2 | f | 88D620 |
| 239 | launch_assist | 1 | 0 / 0 / 0 | 1 | b | 8BCBB0 |
| 275 | gear_reverse | 137 | -0.5 / -0.3165 / 1 | -0.35 | f | 8C2420 |
| 276 | gear_1 | 150 | 0.2 / 0.3269 / 1 | 0.38 | f | 8C2420 |
| 277 | gear_2 | 148 | 0.34 / 0.55 / 1 | 0.52 | f | 8C2420 |
| 278 | gear_3 | 147 | 0.51 / 0.76 / 1 | 0.66 | f | 8C2420 |
| 279 | gear_4 | 150 | 0.62 / 1 / 1.471 | 0.81 | f | 8C2420 |
| 280 | gear_5 | 149 | 0 / 1 / 1.8 | 0.95 | f | 8C2420 |
| 281 | gear_6 | 79 | 0 / 1.349 / 1.639 | 1 | f | 8C2420 |
| 282 | gear_count | 137 | 1 / 4 / 5 | 6 | f | 88D9A0, 8C2420 |
| 292 | suspension_droop_min | 114 | -0.5 / -0.1 / -0.02 | -1 | f | 88D620 |
| 298 | steer_max_angle | 120 | 0 / 40 / 55 | 35 | f | 8AE400, 8AF790, 8AF860, 8B2DF0, 8BD9B0, 8DC450, 8E1F40 |
| 300 | camera0_x | 0 |  | 0 | f | 88DF80 |
| 301 | camera0_y | 148 | 0.96 / 1.27 / 5.2 | 1.05 | f | 88DF80 |
| 302 | camera0_z | 150 | 4.7 / 5.88 / 18.5 | 6.7 | f | 88DF80 |
| 303 | camera1_x | 0 |  | 0 | f | 88E230 |
| 304 | camera1_y | 150 | 0 / 0.45 / 3.32 | 0.2 | f | 88E230 |
| 305 | camera1_z | 4 | -10 / -5.5 / 0 | -2 | f | 88E230 |
| 310 | unused_p310 | 2 | 35 / 35 / 35 | 0 | f | (unread) |
| 313 | unused_p313 | 126 | -0.08 / -0.05 / 0 | -0.06 | f | (unread) |
| 327 | camera2_x | 0 |  | 0 | f | 88DF80 |
| 328 | camera2_y | 0 |  | 0.48 | f | 88DF80 |
| 329 | camera2_z | 0 |  | -0.75 | f | 88DF80 |
| 337 | camera3_x | 0 |  | 0 | f | 88DF80 |
| 338 | camera3_y | 0 |  | 0.6 | f | 88DF80 |
| 339 | camera3_z | 0 |  | -2.2 | f | 88DF80 |
| 340 | camera4_x | 0 |  | 0 | f | 88E230 |
| 341 | camera4_y | 0 |  | 0 | f | 88E230 |
| 342 | camera4_z | 0 |  | 0 | f | 88E230 |
| 344 |  | 133 | 0.01 / 0.1 / 0.2 | 0.03 | f | 8B2DF0, 8BD9B0 |
| 345 |  | 149 | 0.33 / 0.5 / 1 | 0.485 | f | 8B2DF0, 8BD9B0 |
| 349 | balance_handbrake_shift | 1 | -0.1 / -0.1 / -0.1 | 0 | f | 8BD9B0 |
| 350 | balance_reverse_shift | 3 | -0.1 / -0.1 / -0.1 | 0 | f | 8BD9B0 |
| 351 | balance_steer_yaw_shift | 146 | -0.1 / -0.1 / -0.1 | 0 | f | 8BD9B0 |
| 352 |  | 150 | 0 / 0.5 / 0.7 | 0.2 | f | 8B2DF0, 8BD9B0 |
| 353 |  | 149 | 0 / 0.7 / 0.8 | 0.2 | f | 8BD9B0 |
| 354 |  | 148 | 0 / 0.5 / 1 | 0.75 | f | 8BD9B0 |
| 355 | engine_inertia | 150 | 0.0001 / 0.011 / 0.2 | 0.0035 | f | 8C2420 |
| 356 | driveline_inertia | 150 | 0.001 / 0.01 / 0.1 | 0.003 | f | 8C2420 |
| 357 | engine_friction_0 | 150 | 0 / 0 / 10 | 0.1 | f | 8C2420 |
| 358 | engine_friction_1 | 149 | 0.0001 / 0.008 / 0.12 | 0.0035 | f | 8C2420 |
| 359 | engine_friction_2 | 0 |  | 0 | f | 8C2420 |
| 360 | wheel_radius | 144 | 0.26 / 0.335 / 0.71 | 0.3 | f | 8C2420 |
| 361 | drive_ratio | 148 | 0.1074 / 0.2457 / 0.7438 | 0.25 | f | 8C2420 |
| 362 | p362 | 147 | 0.3 / 0.9 / 0.99 | 0.25 | f | 8C2420 |
| 364 | rev_limit_band | 5 | 0.12 / 0.5 / 0.99 | 0.2 | f | 8C2420 |
| 365 | launch_ramp | 37 | 50 / 50 / 800 | 100 | f | 8AF800, 8BCBB0 |
| 366 | p366 | 117 | 0 / 0.25 / 0.4 | 0.2 | f | 8AF800, 8B2DF0, 8BCBB0 |
| 367 | tyre_lat_stiffness | 147 | 3500 / 8500 / 4e+04 | 9000 | f | 8B2370, 8B2DF0, 8B6F50, 8B8110, 8B9780, 8B9900, 8DECD0 |
| 368 | tyre_grip | 134 | 330 / 1105 / 7200 | 1080 | f | 8B2370, 8B2DF0, 8B6F50, 8B8110, 8B9780, 8B9900, 8C0DF0, 8DECD0, 8E1F40 |
| 369 | tyre_long_stiffness | 146 | 3500 / 9500 / 4e+04 | 9000 | f | 8B2370, 8B2DF0, 8B8110, 8B9900, 8C0DF0 |
| 371 | front_drive_share | 40 | 0.15 / 0.3 / 1 | 0 | f | 8AE650, 8B2DF0, 8C0DF0 |
| 373 |  | 149 | 0 / 4e-05 / 0.0002 | 0.0001 | f | 8B2DF0, 8BD9B0 |
| 374 |  | 146 | 0 / 0.0001 / 0.0001 | 0.00015 | f | 8B2DF0, 8BD9B0 |
| 375 | drift_grip_boost | 150 | 0 / 0 / 0.5 | 0.2 | f | 8B2DF0, 8BD9B0 |
| 376 | tyre_mu_slip_scale | 24 | 2 / 5 / 15 | 10 | f | 8B2DF0, 8B6F50, 8B8110, 8B9900 |
| 377 | tyre_mu_sliding | 0 |  | 0.9 | f | 88F630, 8B2DF0, 8B6F50, 8B8110, 8B9900, 8E1F40 |
| 378 | tyre_mu_peak_extra | 1 | 0.25 / 0.25 / 0.25 | 0.45 | f | 88F630, 8B2DF0, 8B6F50, 8B8110, 8B9900, 8E1F40 |
| 379 |  | 144 | 0 / 1.1 / 2 | 1 | f | 8AF860, 8B2DF0 |
| 380 |  | 150 | 0 / 0.6 / 0.8 | 1 | f | 8AF860, 8B2DF0 |
| 381 |  | 25 | 0 / 2.25 / 10 | 2 | f | 8AF860, 8B2DF0 |
| 382 |  | 22 | 0 / 0.05 / 0.2 | 0.05 | f | 8AF860 |
| 383 |  | 3 | 0 / 0 / 0 | 10 | f | 8AF860 |
| 384 |  | 3 | 0 / 0 / 0 | 30 | f | 8AF860 |
| 385 |  | 150 | 0 / 0.55 / 0.8 | 1.5 | f | 8AF860 |
| 386 |  | 150 | 0 / 2 / 2 | 3 | f | 8AF860 |
| 387 |  | 150 | 0 / 0.55 / 0.8 | 2.5 | f | 8AF860 |
| 388 |  | 140 | 0 / 2 / 2 | 1 | f | 8AF860 |
| 389 |  | 150 | 0 / 3 / 5 | 7 | f | 8AF860 |
| 390 |  | 54 | 0 / 2.5 / 5 | 3 | f | 8AF860 |
| 391 |  | 145 | 0 / 2 / 5 | 1 | f | 8AF860 |
| 392 | wheelbase | 150 | 1.84 / 2.794 / 10 | 2 | f | 8BF7B0 |
| 393 |  | 147 | 1.2 / 1.5 / 4 | 1 | f | 8B2DF0, 8BCBB0 |
| 394 | camera5_x | 0 |  | 0 | f | 88DF80 |
| 395 | camera5_y | 0 |  | 0.6 | f | 88DF80 |
| 396 | camera5_z | 0 |  | 0.2 | f | 88DF80 |
| 410 | unused_p410 | 131 | 0.341 / 1.039 / 1.7 | 1 | f | (unread) |
| 411 |  | 130 | 1 / 1 / 7 | 10 | f | 8BD9B0 |
| 412 |  | 2 | 0 / 0 / 0 | 0.1 | f | 8BD9B0 |
| 413 |  | 3 | 0.1 / 0.1 / 0.1 | 0.2 | f | 8B8110 |
| 414 |  | 4 | 5 / 5 / 5 | 0.25 | f | 8B8110 |
| 430 | camera_head_x | 1 | -0.02 / -0.02 / -0.02 | 0 | f | 88DF80 |
| 431 | camera_head_y | 149 | 0.21 / 0.49 / 1.64 | 0.3 | f | 88DF80 |
| 432 | camera_head_z | 146 | -5.64 / 0.11 / 0.71 | 0.19 | f | 88DF80 |
| 433 | camera_head_look_x | 4 | 0.2 / 0.2 / 0.35 | 0 | f | 5B62E0, 5B77E0 |
| 434 | camera_head_look_y | 149 | -0.11 / 0.41 / 1.51 | 0 | f | 5B62E0, 5B77E0 |
| 435 | camera_head_look_z | 1 | -2 / -2 / -2 | -10 | f | 5B62E0, 5B77E0 |
| 438 | camera_head_roll_smooth | 1 | 1 / 1 / 1 | 0.05 | f | 5B62E0, 5B77E0, 5B8350 |
| 443 | camera_head_roll_track | 1 | 1 / 1 / 1 | 0.8 | f | 5B67A0 |
| 451 | camera_head_rear_x | 4 | -0.32 / -0.3 / -0.3 | 0 | f | 5B6420 |
| 452 | camera_head_rear_y | 148 | 0.25 / 0.53 / 2.78 | 0.8 | f | 5B6420 |
| 453 | camera_head_rear_z | 150 | -2.06 / 0.76 / 5.9 | 0.3 | f | 5B6420 |
| 454 | camera_head_rear_look_x | 4 | -0.3 / -0.3 / -0.2 | 0 | f | 5B6420 |
| 455 | camera_head_rear_look_y | 150 | -0.02 / 0.405 / 2.68 | 0 | f | 5B6420 |
| 456 | camera_head_rear_look_z | 8 | 6 / 20 / 20 | 10 | f | 5B6420 |
| 458 | camera_head_look_right_deg | 12 | 30 / 30 / 40 | 45 | f | 5B7EE0, 7E3590 |
| 469 | p469 | 1 | 5.6e+04 / 5.6e+04 / 5.6e+04 | 1e+05 | f | 88D620 |
| 470 |  | 147 | 20 / 25 / 26 | 15 | f | 8AF860 |
| 492 | front_crush_max | 145 | 0.01 / 0.3 / 0.7 | 0 | f | 5B51C0, 873B00, 874700, 87F730, 8831F0 |
| 493 | rear_crush_max | 64 | 0.05 / 0.15 / 0.5 | 0 | f | 873B00, 874700, 87F730, 8831F0 |
| 496 |  | 134 | 0.0002 / 0.005 / 0.05 | 0 | f | 8BD9B0 |
| 497 |  | 120 | 1.15 / 1.5 / 1.95 | 1 | f | 8C0DF0 |
| 498 |  | 1 | 1 / 1 / 1 | 0 | f | 8BD170 |
| 502 | damage_front_wheel_toe | 150 | -5 / -2 / 0 | 2 | f | 874EA0, 8BF7B0 |
| 503 | engine_fire_damage_threshold | 149 | 0.9 / 0.9 / 1 | 0.75 | f | 885E80 |
| 504 | front_struct_damage_cap | 146 | 0.25 / 0.7 / 1 | 0.3 | f | 8858F0 |
| 505 | spring_axle_scale | 93 | 0.5 / 1.1 / 2 | 1 | f | 8BA900 |
| 506 | damper_axle_scale | 147 | 0.85 / 1.15 / 2 | 1.25 | f | 8BA900 |
| 507 | spring_progression | 1 | 0.1 / 0.1 / 0.1 | 0 | f | 8BA900 |
| 508 | damper_rebound_scale | 146 | 2.5 / 2.5 / 4 | 2 | f | 8BA900 |
| 509 | aero_drag | 104 | 0.004 / 0.02 / 0.5 | 0 | f | 88D9A0, 8BE410 |
| 510 |  | 110 | -15 / 7.5 / 80 | 0 | f | 8BD9B0 |
| 511 |  | 131 | 5 / 10 / 40 | 0 | f | 8BD9B0 |
| 512 | engine_torque_rock_angle | 23 | -1.571 / -1.571 / 3.14 | 0 | f | 8BEE70 |
| 513 | unused_p513 | 18 | 3000 / 5000 / 5000 | 2000 | f | (unread) |
| 516 | shift_time | 131 | 0 / 0.1 / 0.4 | 0.2 | f | 8C2420 |
| 517 | tyre_rear_lat_scale | 123 | 0.64 / 1.5 / 2 | 1 | f | 8B2370, 8B8110, 8B9900 |
| 519 |  | 16 | 50 / 90 / 120 | 0 | f | 8B8110 |
| 520 |  | 12 | 0 / 0.25 / 0.75 | 0.5 | f | 8B8110 |
| 521 |  | 16 | 1 / 1 / 1 | 8 | f | 8B8110 |
| 522 | torque_at_idle | 104 | 0.3 / 0.7 / 0.9 | 0.6 | f | 8C2420 |
| 523 | torque_at_redline | 136 | 0.4167 / 0.65 / 0.85 | 0.75 | f | 8C2420 |
| 524 | torque_peak_position | 139 | 0.2644 / 0.55 / 0.85 | 0.45 | f | 8C2420 |
| 525 |  | 5 | 1.2 / 1.2 / 1.5 | 1 | f | 8B8110 |
| 526 |  | 13 | 1.2 / 1.2 / 1.2 | 1 | f | 8B8110 |
| 527 | roll_center_front_y | 150 | 0.15 / 0.25 / 1 | 0 | f | 8BD170 |
| 528 | roll_center_rear_y | 150 | 0.24 / 0.385 / 0.8 | 0 | f | 8BD170 |
| 529 | handbrake_mu_base | 2 | 0.925 / 0.9375 / 0.95 | 1 | f | 8B2DF0, 8B8110, 8B9900 |
| 530 | handbrake_mu_extra | 144 | 0 / 0.2 / 0.75 | 0.5 | f | 8B2DF0, 8B8110, 8B9900 |
| 531 | handbrake_mu_slip | 0 |  | 15 | f | 8B2DF0, 8B8110, 8B9900 |
| 532 | air_stabilize_gain | 145 | 0.03 / 0.03 / 0.1 | 0 | f | 8BE410 |
| 535 | camera6_x | 0 |  | 0 | f | 88DF80 |
| 536 | camera6_y | 140 | 0.65 / 0.935 / 4 | 0.9 | f | 88A790, 88DF80 |
| 537 | camera6_z | 137 | -0.09 / 0.78 / 3.71 | 0.8 | f | 88DF80 |
| 538 | hand_anchor_y (cockpit.md) | 71 | -0.1 / 0.02 / 0.1 | 0 | f |  |
| 540 | camera_head_max_fov | 1 | 90 / 90 / 90 | 100 | f | 5B77E0, 5B8350 |
| 542 | camera_head_speed_shift_z | 83 | 0.125 / 0.175 / 0.275 | 0.2 | f | 5B8350 |
| 544 |  | 2 | 60 / 60 / 60 | 85 | f |  |
| 546 | camera_bonnet_rear_y | 125 | 0.72 / 1.04 / 4.5 | 0.9 | f | 5CCEA0 |
| 547 | camera_bonnet_rear_z | 132 | -4 / -1.3 / 2.25 | -0.8 | f | 5CCEA0 |
| 549 | camera7_x | 0 |  | 0 | f | 88DF80 |
| 550 | camera7_y | 4 | 3.65 / 4.6 / 5.49 | 4.5 | f | 88DF80 |
| 551 | camera7_z | 3 | 10 / 20 / 22 | 14 | f | 88DF80 |
| 552 | camera8_x | 1 | -2 / -2 / -2 | 0 | f | 88E230 |
| 553 | camera8_y | 4 | 0.77 / 1.61 / 2.6 | 1 | f | 88E230 |
| 554 | camera8_z | 4 | -2 / -1 / 5 | -5 | f | 88E230 |
| 559 | hand_anchor_z (cockpit.md) | 40 | -0.3 / -0.05 / 0.1 | 0 | f |  |
| 561 | camera_head_speed_curve | 144 | 0 / 0 / 1 | -1 | f | 5B6660 |
| 568 |  | 1 | 0.75 / 0.75 / 0.75 | 1 | f | 8AF6A0 |
| 569 | clutch_stiffness | 73 | 0.15 / 0.5 / 10 | 1 | f | 8C2420 |
| 570 | clutch_torque | 0 |  | 4 | f | 8C2420 |
| 571 | mirror_left_limit_x | 45 | 0 / 0 / 0.35 | 0.1 | f | 874B00 (86DF80, 86E2A0) |
| 572 | mirror_left_limit_y | 111 | 0 / 0.1 / 0.5 | 0.05 | f | 874B00 (86DF80, 86E2A0) |
| 573 | mirror_left_limit_z | 96 | 0 / 0.05 / 1 | 0.2 | f | 874B00 (86DF80, 86E2A0) |
| 574 | mirror_left_arm_x | 96 | 0 / 0.25 / 0.35 | 0.15 | f | 874B00 (86DF80) |
| 575 | mirror_left_arm_y | 14 | -0.25 / 0.025 / 0.1 | 0.05 | f | 874B00 (86DF80) |
| 576 | mirror_left_arm_z | 55 | -0.5 / 0 / 0.3 | -0.075 | f | 874B00 (86DF80) |
| 577 | mirror_right_limit_x | 32 | 0 / 0 / 0.4 | 0.05 | f | 874B00 (86DF80, 86E2A0) |
| 578 | mirror_right_limit_y | 113 | 0 / 0.1 / 0.45 | 0.25 | f | 874B00 (86DF80, 86E2A0) |
| 579 | mirror_right_limit_z | 108 | 0 / 0.075 / 0.4 | 0.3 | f | 874B00 (86DF80, 86E2A0) |
| 580 | mirror_right_arm_x | 92 | -0.35 / -0.25 / 0 | -0.15 | f | 874B00 (86DF80) |
| 581 | mirror_right_arm_y | 15 | -0.25 / -0.02 / 0.1 | 0.05 | f | 874B00 (86DF80) |
| 582 | mirror_right_arm_z | 53 | -0.2 / 0 / 0.3 | -0.075 | f | 874B00 (86DF80) |
| 583 | camera_head_look_left_shift_z | 143 | 0.1 / 0.2 / 0.25 | 0 | f | 5B7EE0 |
| 584 | camera_head_look_left_deg | 146 | 27 / 35 / 41 | 45 | f | 5B7EE0 |
| 585 | wheel_kingpin_offset | 146 | -0.01 / 0.07 / 0.2 | 0 | f | 88F630 -> 873B00, 874700 |
| 586 | wheel_kingpin_inclination | 19 | -0.15 / 0.05 / 0.05 | 0.1 | f | 88F630 -> 873B00, 874700 |
| 587 | wheel_caster | 73 | -0.15 / -0.1 / 0.2 | 0.1 | f | 88F630 -> 873B00, 874700 |
| 588 | susp_front_arm_length | 125 | 1 / 1 / 3 | 0 | f | 88F630 -> 873B00, 874700 |
| 589 | susp_front_camber_gain | 150 | -1 / 0.5 / 1 | 0 | f | 88F630 -> 873B00, 874700 |
| 590 | susp_front_camber_rest_y | 95 | -0.17 / -0.05 / 0.08 | 0 | f | 88F630 -> 873B00, 874700 |
| 591 | susp_rear_arm_length | 83 | 0.7 / 1 / 2 | 0 | f | 88F630 -> 873B00, 874700 |
| 592 | susp_rear_camber_gain | 141 | -1 / -1 / 1.75 | 0 | f | 88F630 -> 873B00, 874700 |
| 593 | susp_rear_camber_rest_y | 63 | -0.2 / -0.1 / 0.1 | 0 | f | 88F630 -> 873B00, 874700 |
| 594 | enable_tyre_smoke | 11 | 0 / 0 / 0 | 1 | b | 88F630 -> 877720 |
| 595 | wheel_lateral_flex_scale | 150 | 0.5 / 0.5 / 0.5 | 0 | f | 873B00 |
| 596 |  | 75 | 0 / 0 / 1 | 0.5 | f | 8B2370 |
| 597 |  | 2 | -1 / -1 / -1 | 1 | f | 8B2370 |
| 598 | camera_chase_pivot_z | 129 | -0.25 / 0.1 / 5 | 0 | f | 5B0400, 5B0A90 |
| 599 | camera_chase_pivot_y | 144 | -0.5 / -0.1 / 0.9 | 0 | f | 5B0400, 5B0A90 |
| 600 | camera_chase_speed_pullback_z | 1 | 0.5 / 0.5 / 0.5 | 1 | f | 5B0A90 |
| 601 | camera_chase_speed_pivot_z | 5 | 0 / 10 / 10 | 1.5 | f | 5B0A90 |
| 604 | dual_rear_tyres | 19 | 1.401e-45 / 1.401e-45 / 1.401e-45 | 0 | b | 86D9F0 |
| 605 |  | 46 | 88 / 121.5 / 220 | 255 | f | 891670 |
| 606 |  | 1 | 15 / 15 / 15 | 0 | f | 891670 |
