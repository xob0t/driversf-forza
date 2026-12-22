# FH4 stock handling

## Database evidence (confirmed static)

The full FH4 SQLite export supplies the fields used by the existing FH1/FM4
handling reader. A metadata export can still supply names and tyres. The
powertrain check also requires the FH4 car flags and seasonal tyre columns,
since even the older disc databases contain motor tables. The FH4 build
checks the ordinal, media name, year and both tyre sizes before reading the
stock parts. All later lookups for host ranking, model family and stats use
the same supplied database. This matters when two games share a media name.

Across 783 FH4 archives, each ordinal has a stock drivetrain, 779 have a
stock engine and cam, and four have a stock motor. All use the stock
transmission, differential, body and weight joins described in
[handling.md](handling.md). The cam supplies its own maximum curve RPM.

For the four electric cars, join the ordinal to the stock row of
`List_UpgradeMotor`, then follow `MotorID` to `Data_Motor` and
`TorqueCurveFullThrottleID` to `List_TorqueCurve`. Require a unique result
and matching `NumRPMEntriesArray` and `NumTorqueValues` of at least two.
All four have full torque at zero RPM (`v0 = 1`). Their source stall RPM is
zero. DSF's idle parameter p40 still follows the host rule.

The motor records omit the cam's `TorqueCurveMaxRPM`. In 782 of 785 stock
cam rows, that field equals `100 * (NumRPMEntriesArray - 1)`. Applying
that grid to motors predicts the database power independently. At index
`i = round(SimPeakAngVel * 30 / pi / 100)`, compute kW from
`v[i] * TorqueScale * (100 * i) * pi / 30 / 1000` before normalization.
The grid extends beyond redline on every motor.

| Media | Samples | Redline RPM | i | Predicted kW | SimPeakPower / 10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| RIM_Concept2_19 | 126 | 12000 | 98 | 1407.397886 | 1407.397266 |
| JAG_IPACE_18 | 141 | 12600 | 43 | 293.973748 | 293.973560 |
| RAE_Tachyon_19 | 34 | 3000 | 18 | 932.917439 | 932.916894 |
| VW_94_IDR_18 | 171 | 15000 | 112 | 499.955338 | 499.955078 |

## From stock data to DSF

The FH4 build previously retained the host's handling. With the full export
it uses the existing DSF-first rules, including the held-out fits documented
in [handling.md](handling.md). For an unrelated host these take the stock
mass, redline, steering lock, tyre radius, shift time and gear ratios.
The torque rule uses peak Nm and kW. DSF supplies its authored feel sets,
six-speed limit and displayed-speed conversion. A host of the same model
keeps its authored handling with geometry adjustments and Forza steering lock.

`FUN_008BC4D0` governs speed at p160 times 0.447 m/s. For a positive
`Data_Car.TopSpeed-mph`, the existing inverse of the speed display
(`FUN_008994F0`) gives p160. A nonpositive entry would cut throttle at
standstill. Keep the host governor in that case and report the fallback.
The only affected buildable car is `LAM_Bellissima_17` (2616), with
zero recorded speed. Host 214 keeps p160 at 160.01 while 30 values change.

The offline survey in `out/fh4-systems/handling.json` covers 757 of 759
player specifications. Two split-tyre specifications are excluded upstream.
All 757 changed handling, including 21 same-model hosts. Recorded parameters
were finite, with a positive governor, redline above idle and one to six
forward gears. On `MAZ_RX7_97` (424, host 278), 43 values changed. The
result has 1284.12 kg, 7500 RPM, RWD, five speeds, a 4.1 final drive,
0.16 s shifts and p160 of 141.14 world mph for 172 displayed mph.
The second pass with the FH4-only family lookup reproduced all 757
sets of checked parameters and change counts.

## RX-7 VM check (confirmed runtime)

The dyno in vm1-20261222-193617 read back p160 as 141.14012146.
The separate Lua displayedTopSpeed field returned 183.48214722. This
field passes mph directly through the speed display function, whereas
the driving HUD receives m/s (see the speed discussion in handling.md).
The car reached 60 world mph in 3.67 s and 100 in 10.98 s, peaked at
105.43 mph during this run and stopped under braking. These are one
run's results, not a top speed test. See `out/fh4-systems/dyno.json`.
Against the final masked RX-7, only the camera parameters 430, 431,
432 and 434 differed in VO3D. The VSRT sound record was identical.
