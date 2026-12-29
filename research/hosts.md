# Legacy vehicle hosts and donor ranking

The normal [host-free build](host-free.md) uses template 266. Use
`--legacy-host` to rank vanilla vehicles with
[host_select.py](../src/dsfforza/build/host_select.py), or `--host <id>`
to specify a donor. Sound bank ranking is independent. The surveys below
describe the legacy donor path.

## What comes from the host

| Data | What the converter keeps or replaces |
| --- | --- |
| Sound (NONR/VSRT) | [Forza recordings](engine-sound.md) in a vanilla bank structure. The host or `--sound-host` supplies fallback audio if disabled or unavailable. |
| Hierarchy (NONR/UPVH) | The host provides panel records, animation tracks, light slots and collision shapes. Conversion remaps geometry, adjusts hinges and collision, positions markers and assigns lamp groups. |
| Handling (NONR/VO3D) | [DSF tuning](handling.md) starts from the host. The default mapping adjusts parameters using the car's specs and fleet data. |
| Paint (NONR/SPSR) | [Factory palettes and finishes](paint-re.md) come from Forza data. |
| Category and flags (SSIC/VSCT) | The package uses the host's record as its base. |
| Name, badge, picture and stat bars | [Package GUI data](car-packages.md) overrides the registration defaults. `handling_dsf.stat_bars` supplies ratings. |

## The engine sound (confirmed-static)

`VSRT` holds `VSVH` (0x9C bytes), `SBAK` and, on 19 vehicles, `GRBK`:

- `SBAK` is a Wwise SoundBank (`BKHD`, `DIDX`, `DATA`, ...). `BKHD`+0x0C is
  the bank ID, which differs per vehicle; the bank's own sections refer to
  it. No SBAK contains its vehicle's spool ID. All 150 SBAKs differ.
- `GRBK` is a granular engine bank (about 0x5D000 bytes). There are 10
  distinct ones among the 19; 266/268/270/281 (Desanne, Desanne taxi, Grand Caravan civ
  and taxi) share one, so the Desanne probably has a generic granular V6 rather than
  a recorded engine. The other 131 vehicles use a large sample bank
  (`SBAK` about 0x45000 to 0x53000) and no GRBK.
- `VSVH`+0 is the spool ID; the rest are hashes and floats the same across
  many vehicles (event IDs, presumably resolved in the bank or SSIC). The
  VSVHs of related vehicles (the three Trans Ams, Desanne and its taxi, the
  two Grand Caravans, stake and tanker truck) differ only at +0; F-150 vs
  F-350 and Scirocco civ vs rally differ in a few more fields.

So the VSRT is self-contained and keyed by the spool ID at VSVH+0, which
`clone_vehicle.py` already patches. A clone of the 370Z gets the 370Z's
sound. Copying another vanilla car's VSRT into a clone and patching VSVH+0 is
the same operation (`clone_vehicle.copy_sound`, `port_car.py --sound-host
N|auto`, `clone_vehicle.py --sound-host N`). The clone then shares the bank
ID with the sound host, just as every clone already shares it with its host
(266 and its clone were loaded together without trouble, sound not
checked). Untested in game: whether the swapped sound plays. VO3D p40/p42
need not match the sound host: the game normalises the car's own rpm and
maps it onto the bank's range at VSVH+94/+98 (p605/p606 are the speedometer,
not audio). The bank and object IDs being global, and giving a port the
Forza car's own engine: `research/engine-sound.md`.

NONR budget: VSRT is most of the NONR (Desanne 0x63C10 of 0x6C8D0; the
kind-0 limit is 0x6D000). A large sound on a host with a large UPVH can
overflow it; `port_car.py` checks every entry, and the M5 on 266 with the
MP4-12C sound came to 0x6BE90.

## The vanilla fleet as hosts

`uv run dsff host_select survey --tsv research/hosts.tsv` (cached in
`out/cache/host-survey.json`). Per vehicle: VSCT category, body class,
door count, wheels, hub wheelbase and track, length and height (exterior
MODL part 0 box), VO3D mass, gauge IDs, engine and year from `vehicleStats`,
granular sound, and why it can't be a host.

138 of 150 can be hosts (after #334). The 12 that can't: 10 with six wheels
(trucks, buses, rigs, and the transporter trailer 289) and the two
four-wheeled trailers 123 and 131 (no steering marker, no `_Interior`
material; 289 lacks them too).

Vanilla 243 (RUF RT12) used to fail `cockpit.host_cockpit` with `"no hinge at
the steering marker"` because its UPVH carries two role-`0x2F` steering
markers: record 10 (`marker[0]`) at `(0.3366, 3.1523, 0.2141)` (3.000 m above
the wheel) and record 11 (`marker[1]`) at `(0.3366, 0.1523, 0.2141)` (at
hinge 0, record 9, distance `8.9e-8` m). `Driver.exe` (`FUN_0088E310`)
overwrites `spec+0x37E0` at every role-`0x2F` record so the engine uses the
last marker (`markers[-1]`) for the steering wheel, cockpit arms, and chase
driver, while `FUN_0088D3B0` reads only the first marker's `x` (identical on
both records) for the head camera (`cockpit.md`, "Hosts with two steering
markers"). Finding the steering hinge from `markers[-1]` in
`cockpit.host_cockpit` (and returning `markers[-1]` as the steering marker in
`cockpit.head_camera` while keeping `markers[0].x` for `eye`, with
`patch_hierarchy` already moving every role-`0x2F` marker) makes 243 usable
with both gauges (`[1, 2]`), wheel skin `(1, 1, 0, 1)`, 2 doors, front and
rear glass links, and zero survey problems. Across all 150 vanilla vehicles,
only 132 (both markers coincident) and 243 have two steering markers, and
only 243 changes (`SURVEY_VERSION = 8`).

VSCT category byte (last byte of the record; data, one value per VEHC class
family): 0x00 security van, 0x01 fire truck, 0x02 cop, 0x03 ambulance,
0x04 taxi, 0x05 rig, 0x06 trailer, 0x07 truck, 0x08 tow truck, 0x09 limo,
0x0A bus, 0x0B pickup, 0x0C 70s muscle, 0x0D modern muscle, 0x0E van,
0x0F SUV, 0x10 saloon, 0x11 mini car, 0x12 super car, 0x13 sports car,
0x14 drift car, 0x15 rally and buggy, 0x16 classic, 0x17 off-roader (only
the 1988 Wrangler), 0x18 Tanner.

Doors: UPVH part records with roles 31/32 are the front doors (vertical
hinge at |x| about 0.9), 54/55 (52/53 on the Vista Cruiser) the rear doors.
Roles 33/34 share the front doors' hinge on every car, the Desanne
included, so they are not rear doors. 89 usable hosts have 2 doors, 44 have 4.

## What used to assume the Desanne (fixed)

| Assumption | Fleet | Fix |
| --- | --- | --- |
| Hubs found by value: y = -0.398, 0.6 < \|x\| < 1.0, 1.0 < \|z\| < 1.8 (`patch_hubs`) | hub y from -1.31 to 0.005, 44 hosts at y = 0 (Skyline R33, F-150); on any other host no hub moved | `forza2dsf.host_wheels` reads the hubs from the wheel table; `patch_hubs` moves the wheel table, every hinge pivot within 10 cm of a hub, and the wheel bodies |
| Placement with `HOST_HUB_Y` and axle midpoint 0.1155 | axle midpoint from -4.64 (bus) to 0.94 | from the host's wheel table (`ConvertOptions.host_axle_mid` = None) |
| Wheel geometry in full-entry MODL part 31 | 33 four-wheeled hosts split front and rear wheels into two parts (Corvette, GT, Lamborghinis, RUFs ...) | the parts the wheel records point at; the wheel goes into each. The other hosts get a rear copy of their wheel part when the Forza tyres differ (`forza2dsf.split_rear_wheel`, `wheels.md` "Rear wheel parts") |
| Exterior wheel in the last MODL part | right on all usable hosts, but by luck | the parts the wheel records' LOD links name |
| Exterior Chassis/Lights materials in the exterior DRSP (`dsf_materials.install_exterior`) | only 45 vehicles; 105 keep one or both `_LOD1` materials in the interior or full entry | falls back to the interior's, then the full entry's `*_LOD1` materials, used by UID like vanilla |
| Lint: kind 1/2 materials local, in the full entry, or used by the host | vanilla 229 and 251 failed their own lint | `upvh.py lint` accepts any of the car's three entries and every SSIC material/texture; all 150 vanilla cars pass |

The wheel bodies (UPVH bodies table, +0x30) hold the negated hub position
(Desanne record 33: hub (-0.848, -0.398, 1.583), body (0.825, 0.398,
-1.584)). The old code never moved them, so earlier ports had their wheel
bodies at the Desanne's hubs; they now move with the hub (untested in game).
The steering knuckle hinges next to the front hubs (Desanne hinges 3 and 5)
used to be snapped onto the hub; they now keep their offset.
On the Desanne the new `patch_hubs` moves the same 10 positions to the same
places as before plus the 4 bodies: the 370Z on 266 places identically to
the tested fix6 build (`out/hosts/png/desanne-regression.png`).

Things that were already per host: `cockpit.host_cockpit` (steering record,
hinge, marker, gauge slots from UPVH), `cockpit.host_interior` (materials,
needle part), `handling.hub_geometry`, the shared materials PAINT, GLASS,
TRIM and TYRE (SSIC defines them), the glass texture rectangles (SSIC
texture). Paint UV0 points at the shared paint atlas's paint block
(`dsf_materials.PAINT_TEXEL_UV`, the same for every host: `lights.md`,
"Paint"); the chassis atlas's plain cell is the Desanne's fixed texel
(`dsf_materials.DEFAULT_PLAIN`).

## Scoring (`host_select.py`)

Points add up; every host gets a list of reasons.

| Group | Points | Rule |
| --- | ---: | --- |
| Identity | 60 / 30 / 6 | same model (make and normalised model from `vehicleStats` Picture1, year within 4); same model family (first word of the DSF model: Skyline, Mustang, F150); same make. Aliases: Chrysler/Plymouth = Dodge, SRT = Dodge, Raptor = F-150 |
| Engine (the sound) | up to 30 | cylinders equal 12 (within two 5); layout V/I/flat/W 5; aspiration natural/turbo/supercharged/diesel 5 (turbo vs supercharged 2); peak power 8 x (1 - \|ln ratio\| / ln 2); both electric 30 |
| Body | up to 21 | class similarity x 15 (sedan, coupe, convertible, hatch, wagon, muscle, supercar, SUV, pickup, van; partial credit for coupe-muscle, sedan-wagon, SUV-pickup ...); same door count 6 |
| Drivetrain | 4 | FWD/RWD/AWD (4WD = AWD) |
| Size | up to 19 | wheelbase 6 (0 at 0.6 m off), track 3, length 3, height 3, VO3D mass 4 (0 at 1.6x) |
| Era | up to 5 | 0 at 30 years apart |
| Penalties | -3 / -8 / -20 | host lacks speed or tach gauge; a `_drift`/`_rally` variant whose civilian sibling exists; bus or truck for a car |

Excluded unless asked: categories 0x00 to 0x06, 0x08 and 0x18
(`port_car.py --allow-special-hosts`, `host_select.py --allow-special`),
and every host with a converter problem (always). `--sound` (and
`--sound-host auto`) ranks by identity, engine and era only, and excludes
nothing: `port_car.py` asks for the sound host with special entries allowed,
and a converter problem doesn't matter for the sound.

`host_select.same_vehicle` also says when the host is the Forza car itself:
the same model or a badge twin of the same group (Chevrolet Express / GMC
Savana), same body class, years within 4, wheelbase within 2.5% and length
within 4% (1% each for twins). The converter then keeps the host's interior
when Forza ships only a placeholder cockpit (`forza2dsf`, log line
`cockpit: placeholder Forza cockpit and the host is the same vehicle`): 3
cars in `out/build` (Express 2500 Cargo on the GMC Savana, F-350, Taurus
SHO).

Forza side, from the car's game's `gamedb.slt` `Data_Car`: `CylinderID`
(`List_Cylinders.Number`), `EngineConfigID` (V, W, I, rotary, flat,
electric), `AspirationTypeId`, `DriveTypeID`, `SimPeakPower` (100 W),
`CurbWeight` (100 kg), `Year`, `FamilyBodyID`, `Data_CarBody` wheelbase,
track and bounding box. `FamilyBodyID` names are string IDs; the classes
come from the cars in each: 2 to 5 hatchbacks and small cars, 6 SUVs and
pickups, 7 saloons, 8 and 9 roadsters and convertibles, 10 coupes and GTs,
11 mid-engined exotics, 12 to 22 race cars. FH1's family 1 is a catch-all
(Corolla, Camry, Focus ZX4, A4 Avant, RAV4, F-350, Express van, tour bus,
Kenworth truck); the first version mapped it to coupe, so the batch put the
Express van on a Corvette (`batch.md`). Now, in order:

1. bus or truck: make `BUS`/`KEN` (and other truck makes), curb weight from
   4.5 t, or 7 m long;
2. van, pickup, SUV: model-name prefixes and words (Express, Savana,
   Caravan; F-150/F-350, SVT Raptor, Ram, Syclone, El Camino, "SuperCab";
   RAV4, Explorer, Durango, Range Rover ...). Short codes only count for
   their make (BMW X5/X6, Audi Q5/Q7, Mercedes ML/GL, Mercedes Sprinter):
   `MAZ_MX5SL` contains "x5", Toyota's Sprinter is the AE86 coupe, and
   `SAL_S5SRaptor` is the Saleen supercar, not a pickup (it used to be one,
   which put it on a Corvette ZR1 for the wrong reason);
3. the family's class; family 1 gives sedan (wagon by name);
4. convertible by name, muscle for American V8 coupes by name.

The pristine bounding box can't separate them: its height is 2.0 m on the
Focus ZX4, 1.8 m on the Corolla and 1.66 m on the M5.

Doors: Forza has no door sections, and the side-glass names don't say which
pane is a door. `glassLM` is the M5's rear-door window but the door window
behind a vent pane on the 2-door Charger Daytona, Gallardo, MP4-12C and
300SL (the first version counted the Daytona as 4 doors and gave it the
four-door 2009 Charger). The `body` mesh, though, is cut along the real shut
lines (`damage.md`, "Doors and wings as Forza parts"): joined through shared
vertices, its triangles fall apart into front wing, doors, rear quarter and
roof, and each door carries its handle as a small piece of its own.
`_carbin_doors` (`door_count`) measures, at the first LOD past 0, from the
wheelbase midpoint backwards:

- the front door glass: the first left pane (`glassLF/LM/LR`, not the lamp
  glass) after any vent pane (shorter than 0.45 m and ending more than
  0.15 m ahead of the midpoint: Fiesta, Corsa, Colt, C4, Rapide), merged
  with panes that overlap it by more than 0.1 m (CRX del Sol);
- the side panels: pieces of `body` paint facing the left side, at least
  0.12 m2, and the handles: pieces at the side 0.08 to 0.4 m long and at
  most 0.15 m tall, of 12 triangles or more;
- a rear door: a side panel at least 0.5 m long that starts within 0.2 m
  ahead of or 0.12 m behind the front glass's end, ends at most 0.08 m
  behind the rear axle and carries a handle; a rear quarter: such a panel
  that runs on past the rear axle.

4 doors: a rear door, and the front glass ends by 0.175 x wheelbase
(saloons and SUVs 0.06 to 0.167, the Rapide highest). 2 doors: the front
glass ends past that (3-doors from 0.185), or no rear door and the front
glass ends 0.4 m or more behind the midpoint (2-doors 0.40 to 1.11 m,
saloons up to 0.38) or a rear quarter starts behind it. Otherwise no
answer. Coupe, muscle, supercar, convertible and race bodies never get 4
(mid-engined cars' side intakes look like rear doors), and vans, buses and
trucks get none (their glass and doors don't follow a car's). Without a
carbin, or when it can't tell, the body class decides (sedan, SUV, wagon 4;
coupes 2; hatch, pickup, van not scored).

A handle distinguishes a rear door from a rear quarter panel split at the
wheel arch. The Golf GTI VR6 and Civic Mugen have no handle on that panel.
Vertical hidden C-pillar handles (`CIT_DS4_11`, `CHE_Spark_11`,
`SEA_LeonCupraR_10`, `ALF_Giulietta_11`, and FH4 `HON_CivicTypeR_15`) are
detected as compact non-paint, non-glass trim pieces (0.04 to 0.30 m long,
0.15 to 0.30 m tall, 12 triangles or more, excluding `black_glass_breakable`
window frit) sitting inside the side-glass vertical band `[glass_y0, glass_y1]`
and behind the rear door's front half, up to `p[1] + 0.15` m (reusing the
existing 0.15 m handle margin; DS4 sweeps `+0.115` m aft of the lower painted
panel's wheel-arch cutout) capped at `rear_axle + 0.08` m.
Sharp-edged bar handles whose faces split into `< 12`-triangle index components
along hard creases (`FOR_CountrySquire_66`, 52-triangle chrome handle split
into 2–5 triangle faces) are reassembled by exact-position same-material
welding on left-side non-paint/non-glass small pieces at or below the window
sill (`glass_y0 + 0.05` m, above the `+0.0244` m maximum measured across all
105 conventional waist-line Xbox 4-door handles, rejecting cab-roof mouldings
such as `FOR_SVTRaptor_12` at `y = 1.411` above `glass_y1 = 1.362`).

Full before/after replay across all 721 Xbox cars (`FH1` + `FM4` + DLC) and
all 759 FH4 player cars (#1363):

- Xbox (4 / 721 changed, 0 false positives): `FM4/CIT_DS4_11`,
  `FM4/CHE_Spark_11`, `FM4/SEA_LeonCupraR_10`, and `FM4/FOR_CountrySquire_66`
  move from `door_count() = None` (`doors = 2` host-free fallback) to `4`
  (legacy host for `SEA_LeonCupraR_10` also moves from 2-door `274` Scirocco
  to 4-door `127` Giulietta). `VW_GTIVR6_98`, `HYU_Veloster_12`, and all
  other 2/3-door hatches and extended-cab pickups are unchanged.
- FH4 (1 / 759 changed, 0 false positives): `FH4/HON_CivicTypeR_15` (5-door
  FK2 Civic Type R with C-pillar handles) moves from `None` to `4`.

The first rule (2026-10-28) merged panes that touch from the front into the
front door glass and said 2 doors past 0.4 m, 4 by 0.2 m. Over the whole
roster it gave 2 doors to 8 four-door cars (issue #208): the 2004 and 2005
WRX STi, the S204, the 2005 Legacy B4, the Carlton and the Rapide, whose
rear-door pane starts where the front one ends and was merged into it, and
the 2008 and 2012 Range Rover, whose front door glass ends 0.46 m behind the
midpoint on a 2.90 m wheelbase. Three of them were on a 2-door host. It
also took vent panes for the door glass (Fiesta, Corsa VXR and Colt
Ralliart, all 3-doors, got 4) and left most 5-door hatches unanswered.
Survey of the 573 cars (`out/cache`, offline, 2026-10-29; `host-picks.tsv`
first rule -> this one): 43 cars change their door count. All 55 saloons and
15 SUVs now have 4 (6 saloons and both Range Rovers had 2). Hatches: 23 get
4, all real 5-doors (Focus ST 2012, Mazdaspeed3, 308 GTi, Aygo, Leon, Micra,
Versa, ix20, SX4 ...; before 4 hatches had 4, three of them 3-doors: Fiesta,
Corsa VXR, Colt Ralliart), 49 get 2, all real 2- and 3-doors (40 before),
19 none (47 before; the Prius, a 5-door, had 2). Coupe, supercar, race,
convertible and muscle bodies keep 2. The original 573-car survey below
lists the 11 host changes.

DSF side, same pass: buses (category 0x0A) and trucks (0x07, including the
GMC C5500 that VEHC names "Van 07") are classes of their own; the 2009
Charger SRT8 ("Modern Muscle", 4 doors) counts as a saloon; Viper and
Corvette Z06/ZR1 as supercars, not muscle.

The 721-car donor plan matched 47 of 48 vanilla/Forza pairs after
#334. The Scirocco R took civilian 274 instead of rally 275. To replay
donor selection use `port_batch plan --roster --legacy-host`.

### Host 243 (RUF RT12) roster plan survey (#334)

Full 721-car `port_batch plan --roster` (FH1 + FM4 + 16 FM4 DLC packs) before
vs after making vanilla 243 usable (`SURVEY_VERSION = 8`): exactly **2 of 721
cars** change host (all 719 others unchanged, including every Porsche 911 and
host-132 car):

| Car (spool ID, game) | Host before -> after | Score before -> after | Why 243 fits better |
| --- | --- | ---: | --- |
| `RUF_Rt12S_11` (635, FM4) | 240 `RUF_CTR3_2010` -> 243 `RUF_RT12_2010` | 78.37 -> 98.57 | same model family (`RUF_RT12`), wheelbase 2.351 vs 2.345 m (240: 2.626 m), rear-engined 911 hull & rear glass link, seat move 1.4 cm vs 16.4 cm |
| `RUF_Rt12R_11` (634, FH1) | 240 `RUF_CTR3_2010` -> 243 `RUF_RT12_2010` | 74.69 -> 94.12 | same model family (`RUF_RT12`), wheelbase 2.351 vs 2.345 m (240: 2.626 m), 2 doors, H6 BiTurbo 478 kW |

Both RUFs passed lint and drove with aligned steering, hands and camera
on 243 (`vm2-20261221-090851`, `vm2-20261221-091120`). In
`out/rc/host-243-334`, their scores improved from 1.814 to 1.479 and
0.617 to 0.533. The three controls on 240, 205 and 132 were unchanged.

## FH4 rear side doors (#937, confirmed-static)

At `f514185f`, `fh4._host_free_info` reads the FH4 database for the VSCT
specification. The hierarchy makes its own call to `host_select.forza_info`
in `hierarchy_gen.detect_layout`. Because `port_car.build_car` keeps the PC
database out of the disc camera and damage readers, the second lookup
normally searches the Xbox databases. A miss used to return the body
default immediately. For example, `ALF_Giulia_16` gets sedan / 4 from the
full FH4 database and coupe / 2 in the hierarchy. A hit can also give a
misleading class or glass measurement. The 1931 Bentley gets a two-door
glass hint even with the full database.

For loaded FH4 cars in the existing car door classes, use both rear
bindings before either fallback. In `fh4/parts._window_panels`,
`fh4_doors.door_bindings` requires selected exterior `Doors` draws named
`doorlr` and `doorrr`. Each group must be unskinned, with a single
transform on its corresponding `boneDoorLR` or `boneDoorRR`.
`fh4_glass._opens` requires a positive-duration GR2 track on that bone
whose endpoint orientations differ even allowing for q and −q.
`SceneInputs.door_bones` retains the proof. No extra archive read is needed.

The 759 stock player scenes on ocean gave 107 paired bindings, six
singletons and 646 without a proved rear side. All 214 paired sides also
rotate in the closing clip. A raw skeleton name would count the unused
RR bone on `FER_355Berlinetta_94`. A mesh token alone would count fixed
geometry, and a single binding would count the asymmetric
`HYU_VelosterN_19`. The Audi RS7 has both tracks but only RR passes
the common rigid-transform check. It stays on the fallback.

Two of the 107 pairs are split cargo doors. `FOR_Transit_65` is outside
the door rule as a van. `MIN_Traveller_65` is also a van in FH4 bucket 16
but gets the coupe fallback without that row. Where a rigid inward pane
retains the door's bind matrix, compare the modelbin origin
`-transform[3][2]` (see `fh4/mesh._geometry` for the z reversal) with
the rear axle `mid_z + wheelbase / 2`. Both Traveller origins are 1.562 m
aft, behind its 1.070 m axle. All observed side-door origins on the
paired four-wheel cars are ahead of the axle. The source side views
also show the Traveller leaves meeting at the centreline across the
tail. An unglazed door still has the rigid mesh and clip proof.

### Roster replay

Read the 759 `fh4 stock --all --host-free` specifications with `read_car`
and the full export. Compare the full database call and the hierarchy
call separately, then run `detect_layout`, `generate_hierarchy`,
`upvh.parse` and `validate_invariants` for the 757 four-wheel scenes.
Reuse the generated tree where both inputs (class and count) agree.

| Check | Before | After |
| --- | ---: | ---: |
| Full FH4 lookup with four doors | 126 | 149 |
| Host-free trees with both type-1 roles 54 and 55 | 38 | 117 |
| Host-free trees without either role | 719 | 640 |
| Invalid generated trees | 0 | 0 |

The two six-wheel cars keep legacy hosts. No body class changes. A door
pair cannot distinguish a sedan from a hatch, pickup or SUV. In particular
the hierarchy can still report the generic coupe class with four doors.
The Xbox glass and handle rule, including #1363, is unchanged across 722
cached inputs (170 FH1 and 552 FM4). All 79 added pairs have left and
right rear side geometry behind the front doors in the source contact
sheets. No two-door car gained a rear pair.

**Both lookups changed (22)**

`AUS_FX4_64`, `AUS_FX4_Stories_64`, `BEN_8Litre_31`, `CAD_CTSVSedan_16`, `CHE_ImpalaSS_96`,
`dod_chargersrthellcat_15`, `for_crownvictoria_10`, `FOR_FalconGTF_15`, `FOR_FalconXAStreet_72`, `FOR_FalconXAStreet_HE_72`,
`for_superdeluxewoody_46`, `HOL_CommodoreVK_85`, `HOL_CommodoreVL_88`, `HOL_HSVGTSR_96`, `JAG_MkII38_59`,
`MIT_GalantVR4_92`, `QUA_Regalia_23`, `REN_ClioRS16_16`, `ren_cliors_13`, `SUB_199_WRXSTIVT15r_16`,
`SUB_199_WRXSTIVT15rWP_16`, `SUB_LegacyRS_90`.

**Only the host-free hierarchy changed (57)**

`ALF_155_92`, `ALF_Giulia_16`, `ALF_Giulia_HE_16`, `ALF_Stelvio_18`, `AUD_RS4_01`,
`AUD_RS6_15`, `ben_bentayga_16`, `BEN_TurboR_92`, `BMW_M5_18`, `BMW_M5_95`,
`BMW_M5E28_HE_88`, `CAD_XTSLimo_13`, `CHE_ColoradoZR2_17`, `CIT_2CV6Bond_81`, `CIT_DS23_75`,
`FOR_DebertiF150_18`, `FOR_FocusRS_17`, `FOR_FocusRS_RETAIL_17`, `FOR_RangerRaptor_19`, `HON_CivicTypeR_15`,
`HON_CivicTypeR_18`, `INF_Q50ER_14`, `JAG_FPace_17`, `JAG_IPACE_18`, `jag_xes_15`,
`JAG_XFRS_15`, `JEE_Cherokee_14`, `JEE_Gladiator_20`, `JEE_Trackhawk_18`, `KIA_Stinger_18`,
`LAM_LM002_86`, `LAM_Urus_12`, `LAM_Urus_19`, `LR_Velar_18`, `MAS_Ghibli_14`,
`MAS_LevanteS_17`, `MER_A45AMG_13`, `MER_AMGGT4_18`, `MER_E63AMG_13`, `MER_E63SAMG_18`,
`MER_ProjectEAT_17`, `MER_XClass_18`, `MIN_Countryman_18`, `NIS_SentraNismo_18`, `NIS_Titan_17`,
`NIS_Titan_HE_17`, `POR_MacanTurbo_19`, `POR_MecanTurbo_15`, `POR_Panamera_17`, `QUA_RegaliaTypeD_23`,
`RAM_RebelTRX_17`, `REN_MeganeRS_18`, `ROV_SD1_84`, `SUB_WRXSTI_15`, `TOY_HiluxArctic_14`,
`VOL_850_97`, `vol_v60polestar_15`.

**Only the full lookup changed (1)**

`LAN_Delta_92` already had a four-door tree. All 79 changed trees go from
two to four doors. The Hilux previously got two by default on a missing
count. In the full lookup 19 counts move from two to four and four from
unknown to four (`AUS_FX4_64`, `AUS_FX4_Stories_64`, `REN_ClioRS16_16`,
`ren_cliors_13`).

### Packed prediction and limits

Paired stock template-266 fleet packages at spool 1 passed UPVH lint
(12/12). In both Giulias, the I-Pace and the 2015 Civic Type R the new
roles 54 / 55 swing with slot and model pairs (21,24) / (19,22).
The packed mask-64 inward glass uses those pairs on 111 / 112 / 92
triangles per side respectively, previously zero. The 370Z and 2012 M5
retain identical drawn-data digests. This checks topology and cabin
binding only. On the I-Pace the visible exterior door skin still uses
the chassis at mid-door despite the new records (#1375). Held doors,
detached-part packing, and exterior ownership remain separate from
the count. No in-game result is inferred.

### Rear-bone side-door gating and legacy donors (#1394, confirmed-static)

After #1383 enabled `fh4_doors` exterior ownership and 3D hinges on rear roles
`54`/`55`, legacy-donor builds where a donor supplied swinging `54`/`55` roles
could bind non-side FH4 rear bones onto passenger-door roles (e.g.
`MIN_Traveller_65` on donor `266` moving roles `54`/`55` from side panels onto
its behind-axle split rear tailgate, `4,500 -> 18,795` L1 tris, with hinges
moved `1.415 m` aft to `(±0.512, 0.132, -1.450)`).

Surveying all `759` stock FH4 player scenes (`113` cars / `220` proved rear
bones) and all `48` usable vanilla DSF hosts with rear roles `52..55` establishes
exact, parameter-free geometric chasms on both sides:

- **FH4 side rear doors vs split tailgates and centred canopies:**
  - Across all `110` cars with genuine rear side doors (`105` paired 4-door
    cars plus single-right-rear `AUD_RS7_13`, `HYU_VelosterN_19`,
    `VW_Type2_63`, `VW_Type2_HE_63`, `VW_DoubleCab_61` — `215` bones):
    every bone pivots ahead of the rearmost wheel hub in `CarScene`
    (`piv_z - rear_axle <= -0.394 m`, `QUA_Regalia_23`; `<= -0.459 m` among
    pure-1-DOF hinges, `AUS_FX4_64`), pivots on its own side (`|piv_x| >= 0.603 m`),
    and its decoded `Doors` vertices stay strictly on its side of the `x = 0`
    symmetry plane (`min(x * sign) >= +0.4995 m`, `AUD_RS2_95`).
  - Both rear split cargo/barn-door vans pivot strictly behind the rear axle
    and touch/cross `x = 0`: `MIN_Traveller_65` (`piv_z - rear_axle = +0.495 m`,
    `x ∈ [-0.545, +0.013]` / `[-0.0001, +0.545]`) and `FOR_Transit_65`
    (`+0.926 m`, `x ∈ [-0.743, 0.000]` / `[-0.075, +0.743]`). Empty pivot-Z
    chasm: `0.889 m` (`[-0.394, +0.495] m`).
  - `HOT_2JetZ_18` rigs its centred top cockpit canopy on `boneDoorLR`
    (`piv_x = -0.050 m`, `x ∈ [-0.250, +0.250]`, outward normal `+0.999 y`),
    straddling `x = 0`. Empty inner-X chasm: `0.500 m` (`[0.000, +0.500] m`).
- **Vanilla DSF donor roles `54`/`55`:**
  - On `host 259` (`VW_Camper_1965`), both role `54` (`piv = (-0.836, 0.554, +0.768)`)
    and role `55` (`piv = (-0.836, 0.554, -0.451)`, `ax = (0, -1, 0)`) are
    right-side cargo door leaves (`x < 0` in DSF). On `VW_Type2_63` and
    `VW_Type2_HE_63` (automatic legacy donor `259`), FH4 `boneDoorRR` is the
    exact rear right-side cargo door leaf (`x ∈ [-0.850, -0.678]`,
    `z ∈ [-0.454, +0.184]`, FH4 3D hinge `(-0.817, 0.681, -0.444)` axis
    `(-0.0523, -0.9986, -0.0036)`): it swings cleanly outward across
    `15°..90°` with `0 / 3,330` inward/clipping points, recovers all
    `4,209 / 4,209` L1 tris (`+962` previously missed, `-306` foreign evicted),
    and cuts L3 door tears from `2.81 m` to `0.35 m`. Donor `259`'s wrong-side
    role `54` (`px < 0`) is rejected for left-side `boneDoorLR`.
  - On rear-barn-door donors `118`/`277`/`301` (`Prison_Van`/`Security_Van`,
    `pz = -2.885 < -1.75`), `198` (`GMC_Savana_2005`, `-2.696 < -1.64`),
    `200` (`GMC_Vandura_1983`, `-2.725 < -1.59`), and `208`
    (`Jeep_Wrangler_1988`, `px = -0.495`, `pz = -1.659 < -1.04`), donor roles
    `54`/`55` sit behind the donor rear axle (`pz <= min(wheels.z)` in DSF
    `+z`-forward space) and are rejected by `fh4_doors.swinging_doors`.

`fh4_doors.door_bindings` and `fh4_doors.door_hinges` now require rear bones
(`boneDoorLR`/`boneDoorRR`) to pivot ahead of the archive's `CarScene` rear
axle and stay strictly on their own side of `x = 0`. Both
`fh4_doors.swinging_doors` and `fh4_doors.active_door_hinge` (shared by
`hierarchy_patch._patch_hinge` and `hierarchy_gen.finalize_host_free_upvh`)
additionally verify that donor UPVH roles `54`/`55` hinge on the matching side
ahead of the donor rear axle (evaluating unpatched `damage.upvh`, with
`len(panels_with((role,))) == 1`) and that rear `DoorSection` geometry at the
bone's finest LOD (`LOD 1` / FH4 `LODS0`, excluding coarse `LOD >= 2` bilateral
handle/quarter-glass merges on `ALF_Giulia_16`, `ALF_Giulia_HE_16`,
`BMW_M5_09`, and `dod_chargersrthellcat_15`; see `research/fh4-glass.md`,
`#937`) stays strictly on its bone's side of `x = 0` — preventing a 4-door car
built on donor `259` (`AUS_FX4_64 --legacy-host --host 259`) or a barn-door
donor (`198`) from writing a rejected FH4 rear hinge onto an opposite-side or
behind-axle donor panel.

Full 759-car replay changes `door_bindings` on exactly `3 / 759` cars
(`MIN_Traveller_65`, `FOR_Transit_65`, `HOT_2JetZ_18`: `113 -> 110` rear-bone
cars; `0` changes across all `105` paired 4-door cars, `AUD_RS7_13`, and the
`4` single-right-rear side-door cars). Paired builds (`out/verify1394`) pass
`dsfcar.validate == []`: `MIN_Traveller_65` on donor `266` restores roles
`54`/`55` from `18,795 -> 4,500` L1 tris and removes behind-axle `fh4` hinges;
`FOR_Transit_65` on donor `198` removes behind-axle `fh4` bindings/hinges
(`10,076 -> 8,631` L1 tris); `VW_Type2_63` on automatic legacy donor `259` and
all `6` host-free 4-door controls (`JAG_IPACE_18`, `for_superdeluxewoody_46`,
`BMW_M5E28_88`, `AUS_FX4_64`, `FOR_SVTRaptor_12`, `AUD_RS7_13`) retain
byte-identical `car.sp` payloads.

## Original 573-car survey (`out/host-picks.tsv`)

Regenerate the donor list with
`uv run dsff host_select roster --tsv out/host-picks.tsv`. The October
survey used 87 vanilla donors with all 573 cars extracted. Door counts
from #208 changed 11 choices.


| Car | Doors | Host before -> after | Why the new one is better |
| --- | --- | --- | --- |
| SUB_WRXSTi_04, SUB_S204_06 | 2 -> 4 | 274 Scirocco (2-door hatch) -> 136 A4 | four-door saloon on a four-door saloon, turbo four on a turbo four |
| LOT_Carlton_89 | 2 -> 4 | 229 Skyline R33 (coupe) -> 196 Taurus SHO | four-door saloon on a four-door saloon, turbo six (281 kW) on a turbo V6 (272 kW), instead of a coupe |
| VAU_CorsaVXR_09 | 4 -> 2 | 127 Giulietta (5-door) -> 274 Scirocco | 3-door hatch on a 3-door hatch (the old count took its vent pane for the door glass) |
| REN_Clio197_07 | none -> 2 | 127 Giulietta -> 274 Scirocco | 3-door hatch on a 3-door hatch |
| HYU_ix20_11, SUZ_SX4_11 | none -> 4 | 128 MiTo (3-door) -> 127 Giulietta | 5-door hatch on a 5-door hatch |
| SEA_LeonSupercup_07 | none -> 4 | 274 Scirocco -> 127 Giulietta | 5-door Leon body on a 5-door hatch |
| KIA_Ceed_11, NIS_Versa_09, SUZ_Liana_02 | none -> 4 | 128 MiTo -> 179 Neon | four doors on four doors (the host's rear door records take the Forza rear doors), and an unblown I4 of 98 kW for 78 to 92 kW; flagged: a hatch on a saloon, the Ceed 0.1 point ahead of the 5-door Giulietta |

All 11 cars spawned and drove on the new hosts in VM runs
`vm2-20261029-133011` and `vm1-20261029-133822` (`out/s208/after`).
The four-door hosts supplied the rear door records the previous two-door
hosts lacked. The rear doors swung on eight of the nine four- and
five-door cars. On the ix20, whole Forza components accounted for only
0.09 of the 0.54 m² assigned to the rear door on the −x side.
`shut_line_parts` kept both doors fixed because they move as a pair.

The Range Rovers, the 2005 WRX STi, the 2005 Legacy B4 and the Rapide keep
their hosts (4-door already, or the door count didn't decide); the C1 (4 ->
none), the Prius (2 -> none) and 26 other hatches change their count but
not their host.

The original review flagged 28 picks. The largest gaps were vehicles
with no close match, including the tour bus (8.3 m wheelbase on 6.5 m),
Kenworth (7.0 m on 4.9 m), W16 Veyrons and rotaries. Identity could win
over roof style, as on the CTS-V coupe. The table above records the
hatchbacks matched to a saloon for its rear doors.

## Host selection checks

The five-car check (`out/hosts/ported-hosts.sp`) selected 227 for the
370Z, 147 for the M5, 229 for the Skyline R32, 193 for the Boss 429 and
251 for the Raptor. The R33 (229) sits in the drift category but its
VO3D has ordinary road-car values. The drift variant of the 370Z (299)
does differ from 227 in tyre, handbrake and drag terms.


## Open

1. Verify playback and RPM response in game (#202). The original
   `ported-sound.sp` swapped vanilla banks. Current ports use
   [Forza engine banks](engine-sound.md) by default.
2. Whether moving the wheel bodies changes anything (they were left at the
   Desanne's hubs before).

See [Collision hull](damage.md#collision-hull-210) for the root hull change
in #210 and the table above for the replacement of host paint sets.
