# Exhaust Tip Placement

See also [`upvh.md`](upvh.md#exhaust-markers-confirmed-static-fix-confirmed-runtime) for DSF's UPVH `role 0x4D` (77) parser (`FUN_0088E310`), 4-slot engine cap (`spec+0x39A0..0x3A50`), particle emitter (`FUN_00881DD0`), and the geometric opening detector (`src/dsfforza/convert/exhaust.py`) used for Xbox (FM4/FH1) cars and fallback cases.

## Authoritative FH4 `Locators.xml` stock exhaust locators (#1257, 2026-12-29, confirmed-static)

### Confirmed-static audit across all 759 FH4 stock player archives

Audited all 759 FH4 stock player car archives (`Dash` + `Floor` exterior stock parts) against `6f8df4cc`:

1. **Archive presence and XML format:**
   - All **759 / 759** stock player archives contain `Locators.xml` (`<CarLocators Version="2">`, 35,096 `<Locator Version="3">` records).
   - Every archive emits unescaped `<root>` inside attribute values (`<AttachToBone BoneName="<root>" Snap="0"/>`). Escaping raw `<`/`>` inside double-quoted attribute values parses **759 / 759** files with 0 errors.
   - All **1,675 / 1,675** stock exhaust locator records bind to `BoneName="<root>" Snap="0"`.

2. **Locator name schema (`EXHAUST_LOCATOR_NAME = r"carlocator_exhaust_\d+"`, case-insensitive):**
   - Non-emitter audio locators (`Audio_Exhaust`: 542, `Audio_Exhaust_001`: 1, `Audio_Exhaust_002`: 1) are distinct from tailpipe tip locators.
   - Across all 759 archives, **1,793 of 1,795** `carLocator_Exhaust*` rows match `^carlocator_exhaust_\d+$` (`carLocator_Exhaust_<N>`: 1,736; `carLocator_exhaust_<N>`: 56; `carlocator_Exhaust_<N>`: 1).
   - The sole 2 non-matching rows in the entire roster are on `JAG_Etype_61` (`carLocator_exhaustL`, `carLocator_exhaustR`): orphaned entries with identity rotation (`r3 = (0, 0, +1)` pointing forward) duplicating the car's valid `carLocator_Exhaust_001` and `carLocator_Exhaust_002` (both pointing `(0, 0, -1)`). Requiring the numbered schema excludes them cleanly with zero per-car exceptions.

3. **Stock vs upgrade `UpgradeInfo` filtering (derived from `CarScene.upgradable_parts`):**
   - Each `<Locator>` carries `<UpgradeInfo IsUpgradable="..." PartType="..." UpgradeLevel="..." PartId="..." ParentUpgradeId="..."/>`.
   - **Unbound locators:** `PartId == -1` and `UpgradeLevel == 4294967295` (`0xFFFFFFFF`, 1,611 rows across the roster) are always active on the stock car.
   - **Bound locators (`PartId != -1`, 184 rows across 37 cars):** active on the stock car iff `PartId` is a stock upgrade of `PartType` in `CarScene.upgradable_parts`, using the exact same stock rule as `fh4/scene.py`'s `stock(scene)`: `u.is_stock and u.parent_is_stock`, keyed by `part.get_type_name()`.
     - Checking `UpgradeLevel == 0` alone is wrong on `LAN_DeltaS4_86`, whose rally widebody rear bumper (`PartId=1661001`) has `UpgradeLevel="0"` and `is_stock=1` but `parent_is_stock=0` (`car_body_id=1661001`).
     - Checking `PartId` across all part types without `PartType` scoping is wrong on `BEN_ContinentalGTS_13` / `_HE_13`, whose aftermarket `SideSkirts` (`PartId=2041001`, `is_stock=0`) shares its numeric ID with a stock `ChassisStiffness` upgrade.
     - Four cars without widebody upgrades (`FIA_X19_75`, `VW_GTIVR6_98`, `for_focusrs_03`, `ope_manta400_84`) omit `CarBody` (type `2`) from `scene.upgradable_parts` while binding their stock exhaust locator to `PartType="CarBody" UpgradeLevel="0" PartId=scene.ordinal*1000`. Defaulting `stock_by_type["CarBody"] = {scene.ordinal * 1000}` when `CarBody` is absent resolves all four with **0 anomalies** across all 759 cars.
   - Result: **747 / 759** stock player cars supply **1,675** stock exhaust locators; **12 / 759** (`343_Warthog_15`, `BMW_i8Roadster_19`, `JAG_IPACE_18`, `LEG_Cooper_67`, `LEG_Senna_19`, `NIS_118_240SXFD_95`, `NIS_777_240SXFD_97`, `RAE_Tachyon_19`, `RIM_Concept2_19`, `TOY_1_BajaTruck_93`, `TOY_1_BajaTruckWP_93`, `VW_94_IDR_18`) have 0 exhaust locators and 0 geometric tips.

4. **Coordinate frame and flow vector (`SceneTransform`):**
   - `SceneTransform` is a row-major 4×4 transform in FH4 scene space (`+y` up, `+z` front): row 4 (`value._41.._43`) is the outlet position and row 3 (`value._31.._33`, local `+Z`) is the outward exhaust flow unit vector.
   - Across all **1,675 / 1,675** stock exhaust locators: 0 non-finite entries, 0 non-unit `r3` vectors (`|‖r3‖ - 1| <= 0.02`), 0 forward-pointing (`r3.z > 0.1`) vectors, and 0 inward-pointing side-exit vectors. Upturned hood/top exits (`FOR_Hoonicorn_65`, `MCL_600LT_19`, `FOR_11_F150TrophyTruck_14`, `NIS_232_240SXFD_96`, `AUD_TypeD_39`) and downturned tips (`AMC_Hornet_74`, `DOD_Dart_68`, `CHE_777_CorvetteFD_13`) carry their exact authored flow angles.
   - Converting into `ForzaCar` space (`-z` front) applies the exact same Z negation as `fh4/mesh.py` (`xyz[:, 2] *= -1`, `nrm[:, 2] *= -1`): `position = (px, py, -pz)`, `direction = (rx, ry, -rz) / ‖r‖`.
   - Stock axle rake (`_rake_pose`) rigidly pitches both `position` and `direction` around `(0, y_pivot, mid_z)` by `theta` via `wheels._pitch_point` / `wheels._pitch_vector`, matching `car.body`, `door_hinges`, and `plate_locators`.
   - `Placement(dy, dz)` maps `ForzaCar` space to DSF space via a 180° Y rotation + translation: `centre = (-x, y + dy, -z + dz)`, `direction = (-dx, dy, -dz)`. With zero rake and `Placement(0, 0)`, this reduces directly to `(-px, py, pz)` and `(-rx, ry, rz)`.

5. **DSF 4-marker `role 77` cap (>4 stock locators, 5 cars):**
   - Five stock FH4 cars have >4 stock exhaust locators: `AUD_TypeD_39` (8), `HOT_BoneShaker_11` (8), `MER_G63AMG6x6_14` (6), `PLY_AtomicPunkBJ_59` (8), `QUA_RegaliaTypeD_23` (9).
   - `exhaust._select_locator_tips` caps to `MAX_MARKERS = 4` deterministically with left/right symmetry: splits `x < 0` and `x > 0` (allocating `cap // 2 = 2` per side when both sides have >= 2, filling any surplus from `x == 0` then the fuller side), and picks maximally separated real locator points within each side (farthest 3D pair / greedy farthest-point spread). Every selected marker sits on an actual pipe mouth with exact L/R mirror symmetry across all 5 cars, and ensures `hierarchy_gen._detect_exhausts` assigns balanced left (`role 136`) and right (`role 15`) parents.
   - Point locators carry `size=(0.0, 0.0)`; `_twins` and `targets` require `size[1] > 0.0` before testing aspect ratio `size[0] >= TWIN_ASPECT * size[1]` so point locators never trigger twin-opening splits.

6. **Fail-closed fallback:**
   - Missing or malformed `Locators.xml`, missing `CarScene`, non-finite coordinates, or zero-length direction vectors fail closed (`[]`) and fall back cleanly to `exhaust.find_tips`'s existing geometric detector. All Xbox (FM4/FH1) cars pass no locators and keep the geometric path unchanged.

### Full-roster replay (`6f8df4cc` before vs after)

Replayed all **759 FH4 stock player cars** (`fh4.read_car` with database axle layout and stock rake, `Placement(0, 0)`) and all **721 cached Xbox cars** (170 FH1 + 551 FM4, `forza2dsf.load_car`, `Placement(0, 0)`):

| Source | Cars | Tip counts `0 / 1 / 2 / 3 / 4 / >4` | Total tips | `<=4` targets | Match vs stock locators (cap 4) |
| --- | ---: | --- | ---: | ---: | --- |
| FH4 before (`6f8df4cc`) | 759 | `17 / 205 / 367 / 11 / 151 / 8` | 1,631 | 1,608 | 695 / 759 (683 / 747 nonzero) |
| FH4 after (`Locators.xml`) | 759 | `12 / 190 / 375 / 12 / 170 / 0` | 1,656 | 1,656 | **759 / 759** (**747 / 747** nonzero) |
| Xbox (FH1 + FM4) before & after | 721 | `12 / 172 / 411 / 7 / 117 / 2` | 1,495 | 1,491 | 0 diffs (`has_loc=0`, `twins_diff=0`, `targets_diff=0`) |

- **747 / 759** FH4 cars use `Locators.xml`; **12 / 759** fall back cleanly to geometric detection (`0` tips).
- **70 / 759** FH4 cars change tip count; **0** locator tips trigger `_twins`; **0** cars exceed 4 tips.
- Distance from after tips to nearest exhaust-mesh vertex across 1,648 tips: median **34.2 mm** (~half the median 74 mm pipe diameter), p90 **51.0 mm**; to nearest body vertex across 1,656 tips: median **36.7 mm**, p90 **66.5 mm**.
- Key resolved failures:
  - All 5 zero-tip FH4 ICE cars recovered: `FOR_11_F150TrophyTruck_14` (`0 -> 2`, `d_exh = 39.3/44.8 mm`), `NIS_232_240SXFD_96` (`0 -> 2`, `d_exh = 40.4/45.2 mm`), `MRC_CougarEliminator_70` (`0 -> 2`, `d_body = 116.6 mm`), `PEN_Cholla_11` (`0 -> 1`, `d_body = 16.1 mm`), `BMW_i8_15` (`0 -> 1`, `d_body = 24.4 mm`).
  - Severe wrong-location misses resolved: `FOR_Hoonicorn_65` & `FOR_HoonicornV2_65` (`3,441.6 mm` shift from rear bumper to twin hood-exit turbo pipes, `d_body = 33.8/42.7 mm`), `MER_ProjectEAT_17` (`985.4 mm` shift from asymmetric right-only downturned to symmetric L/R rear exits, `d_body = 23.7/29.4 mm`), `MAS_8CTF_39` (`4 -> 1`, `902.2 mm` shift from side joints to rear tailpipe, `d_exh = 31.6 mm`), `MAS_300S_57` (`1 -> 2` stacked side pipes, `d_exh = 10.9/23.9 mm`).
  - Merged quad/dual and extra-box misses resolved: `LAM_Urus_19` (`2 -> 4`), `LAM_Urus_12` (`2 -> 4`), `AUD_RS7_13` (`2 -> 4`), `BUG_VeyronSS_11` (`2 -> 4`), `MER_AMGGT_15` (`2 -> 4`), `BUG_Divo_19` (`5 -> 4`, spurious 5th box removed).

### Paired `--host-free` build verification

Built 7 cars (`FOR_Hoonicorn_65`, `MER_ProjectEAT_17`, `FOR_11_F150TrophyTruck_14`, `LAM_Urus_19`, `BUG_Divo_19`, `LEX_LFA_10` control, and Xbox control `fh1/ALF_8C_08`) before (`6f8df4cc`) and after in `--host-free` mode:
- `dsfcar.validate == []` on all 7 cars.
- `0` non-UPVH chunk diffs across all 7 cars (drawn exterior/interior/full meshes and textures are byte-identical); `ALF_8C_08` `.sp` is 100% byte-identical.
- Every built UPVH `role 77` marker position and flow quaternion was projected onto the 3D exterior render and visually confirmed dead-center on the actual exhaust openings.
