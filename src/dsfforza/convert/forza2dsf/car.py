"""The Forza car: its folder, carbins and brake rotors, and its dimensions (CarDims)."""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from dsfforza.convert import forza_materials
from dsfforza.convert.forza2dsf.materials import vanilla_sections
from dsfforza.convert.forza2dsf.wheels import ROTOR_CARBINS
from dsfforza.formats import carbin

if TYPE_CHECKING:
    import numpy as np

# --- the Forza car --------------------------------------------------------------


def find_file(folder: Path, relative: str) -> Path | None:
    """Case-insensitive lookup of a relative path in an extracted car folder
    (FH1 has Physics/MAXData.xml and NIS_370Z_10.carbin, FM4 physics/maxdata.xml
    and nis_370z_10.carbin)."""
    here = Path(folder)
    for part in relative.replace("\\", "/").split("/"):
        if not here.is_dir():
            return None
        here = next((p for p in here.iterdir() if p.name.lower() == part.lower()), None)
        if here is None:
            return None
    return here


@dataclass(frozen=True)
class PlateLocator:
    """Forza-space exterior plate base slab extracted from a stock scene attachment.

    Stored on SceneInputs (never on car.body) so --no-plates and plateless hosts
    never emit source plate geometry.
    """

    positions: np.ndarray  # (N, 3) float64 unique vertices in Forza model space
    normals: np.ndarray  # (N, 3) float64 vertex normals in Forza model space
    bone: str = ""  # skeleton bone name (e.g. "boneTrunk", "boneBumperF_license")


@dataclass(frozen=True)
class ExhaustLocator:
    """Forza-space stock exhaust tip locator from an FH4 archive's `Locators.xml`.

    `position` and unit `direction` live in ForzaCar space (matching `car.body`
    vertices, with stock rake pitch already applied when present; before `Placement`).
    """

    position: tuple[float, float, float]
    direction: tuple[float, float, float]


class BodySections(list):
    """List of body sections optionally carrying authoritative stock exhaust locators."""

    def __init__(self, iterable=(), *, exhaust_locators: tuple[ExhaustLocator, ...] = ()):
        super().__init__(iterable)
        self.exhaust_locators = tuple(exhaust_locators)


@dataclass(frozen=True)
class SceneCalipers:
    """Pre-transformed stock brake calipers from an FH4 scene (hub-relative Forza space).

    Each corner section carries FH4 LOD0 (`lod=0`, in `lod0_vertices`) for the
    exterior entry and FH4 LOD1 (`lod=1`, in `lod_vertices`, falling back to
    LOD0 on corners lacking LOD1) for the full entry. UVs are pre-packed into
    the sRGB DXT5 `atlas` DDS (`dwCaps |= 0x8000`).
    """

    sections: dict[str, carbin.Section]
    atlas: bytes
    axles: frozenset[str] = frozenset({"front", "rear"})


@dataclass
class SceneInputs:
    """Decoded stock scene data supplied in lieu of disc sidecars."""

    cockpit: list
    gauges: dict
    colours: list
    panel_groups: Callable | None = None
    tyres: dict[str, tuple[float, float]] | None = None
    rear_wheel: list | None = None  # separate LR rim and tyre, e.g. FH4 dual rear wheels
    rear_wheel_lods: set[int] | None = None  # shared FH4 rim, only these LODs have a different rotor
    digital_panel: object | None = None  # FH4 printed instrument markings
    exterior_backing: list = field(default_factory=list)  # drawn only after damage assignment
    door_panes: frozenset[str] = frozenset()  # ordinary FH4 panes rigidly attached to a front door
    door_bones: frozenset[str] = frozenset()  # proved rigid FH4 front-door bones ("boneDoorLF", "boneDoorRF")
    door_hinges: dict = field(default_factory=dict)  # UPVH role (31/32) -> fh4_doors.DoorHinge (Forza space)
    right_spinners: dict[str, carbin.Section] = field(default_factory=dict)  # RF/RR, only the handed CH2 draws
    rake_pose: tuple[float, float, float] | None = None  # (y_pivot, mid_z, theta) applied by fh4._apply_rake_pitch
    plate_locators: tuple[PlateLocator, ...] = ()  # FH4 stock Plate base slabs (never in car.body)
    exhaust_locators: tuple[ExhaustLocator, ...] = ()  # FH4 stock `carLocator_Exhaust_<N>` entries (Forza space)
    calipers: SceneCalipers | None = None  # FH4 stock non-spinning brake calipers
    forzavista: list = field(default_factory=list)  # FH4 SLOD for damage panels in the full entry


@dataclass
class ForzaCar:
    name: str
    folder: Path
    sections: list
    body: list  # vanilla body sections (upgrade variants dropped), wheel excluded
    wheel: list
    # {"front"|"rear": sections of the left rotor carbin} (ROTOR_CARBINS, brake_rotor_section)
    rotors: dict = field(default_factory=dict)

    scene: SceneInputs | None = None
    factory_livery: bool = False

    @property
    def game(self) -> str:
        if self.scene is not None:
            return "FH4"
        return carbin.game_of(self.sections)


# The wheel archive's carbin (media/wheels/<car>), cached by port_car.extract_wheel
# under this name: one section `wheel`, the same model as the main carbin's.
WHEEL_CARBIN = "wheel.carbin"


def _has_tyre(wheel_sections) -> bool:
    return any(
        sub.lod > 0 and sub.material.lower().startswith(("tire", "tyre"))
        for s in wheel_sections
        for sub in s.subsections
    )


def load_car(folder: Path, name: str, gamedb: Path | None = None) -> ForzaCar:
    """The car's main carbin. The wheel is its `wheel` section; without one, the
    vanilla variant of a `wheela`/`wheelb` pair (the Minis), else the `wheel` section
    of the wheel archive's carbin (Ferrari 360 and Dino, Gallardo 05, Esperante,
    Corvette Grand Sport: their main carbin has no wheel). The wheel archive's also
    stands in for a main-carbin wheel with no tyre at any LOD: MER_SLR_05's is one mesh on
    its `4_MER_SLR_05_damage` technique, AST_V12Zagato_12's `body` and `interior` (tyre and
    rim in one), which drew as flat grey discs; their wheel archives hold the real wheel
    (tire, rim, inner_rim, blur_rim; the same size), #407."""
    path = find_file(folder, f"{name}.carbin")
    if path is None:
        raise FileNotFoundError(f"{name}.carbin not in {folder}")
    sections = carbin.parse(path.read_bytes())
    db = gamedb if gamedb is not None else cached_gamedb(folder)
    vanilla = vanilla_sections(sections, name=name, gamedb=db)
    wheel = [s for s in sections if s.name == "wheel"]
    if not wheel:
        # Minis (`AUS_MiniCooperS_65`, `AUS_ShowCaseMiniCooperS_65`) store `wheela`/`wheelb`.
        wheel = [s for s in sections if s.name.lower() == "wheela"]
    wheel_archive: Path | None = None
    if not _has_tyre(wheel):
        archive = find_file(folder, WHEEL_CARBIN)
        if archive is not None:
            own = [s for s in carbin.parse(archive.read_bytes()) if s.name == "wheel"]
            if own and (not wheel or _has_tyre(own)):
                wheel = own
                wheel_archive = archive
    if not wheel:
        raise ValueError(f"{name}: no wheel section (main carbin or {WHEEL_CARBIN})")
    taken = {id(s) for s in wheel}
    car = ForzaCar(
        name,
        Path(folder),
        sections,
        [s for s in vanilla if s.name != "wheel" and id(s) not in taken],
        wheel,
        load_rotors(folder),
        factory_livery=forza_materials.has_factory_livery(db, name, folder=folder),
    )
    try:
        st = path.stat()
        car._carbin_stat = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    except OSError:
        pass
    if wheel_archive is not None:
        try:
            wst = wheel_archive.stat()
            car._wheel_carbin_stat = (str(wheel_archive.resolve()), wst.st_size, wst.st_mtime_ns)
        except OSError:
            car._wheel_carbin_stat = False
    else:
        car._wheel_carbin_stat = None
    return car


def load_rotors(folder: Path) -> dict:
    """{"front"|"rear": sections} of the car's cached rotor carbins (ROTOR_CARBINS); an axle
    without one, or whose carbin doesn't parse, is left out."""
    rotors = {}
    for axle, name in ROTOR_CARBINS.items():
        path = find_file(folder, name)
        if path is None:
            continue
        try:
            sections = carbin.parse(path.read_bytes())
        except (carbin.CarbinError, struct.error, IndexError):
            continue
        if any(sub.triangles() for s in sections for sub in s.subsections):
            rotors[axle] = sections
    return rotors


@dataclass
class CarDims:
    """Where the Forza car's wheels are, in Forza model space (metres)."""

    wheelbase: float
    # Forza model z of the wheelbase midpoint, where the arches centre: gamedb.slt's
    # Data_CarBody.BottomCenterWheelbasePosZ, else MINUS MAXData's BottomCenterWheelbasePos.z
    # plus the wheel model's own z offset (car_dims). MAXData's z is measured towards the
    # front (+z forward) while the model's front is at -z: the wheel arches of the Cuda,
    # Mustang Boss 429 and Veyron centre on -z (-0.24 / -0.20 / -0.12 against z = +0.203 /
    # +0.213 / +0.122); the gamedb's value is the model's own z (MAXData's negated on 558
    # of the 573 roster cars).
    mid_z: float
    track_outer: float  # front track, outer tyre wall to outer tyre wall
    radius: float  # tyre radius, measured on the wheel model
    tyre_width: float  # measured on the wheel model
    source: str  # where wheelbase/track/mid_z came from
    # How far Forza's ground lies below the model's y = 0: StockRideHeight, plus how far
    # below y = 0 the body's bottom is (a negative BottomCenterWheelbasePos.y). Model y = 0
    # is the bottom of the body at the wheelbase centre on 549 of the 573 cars (y 0; 370Z:
    # ride height 0.144, MAXData's collision box reaches y = -0.14, the body itself -0.055);
    # without the ride height the body sat 0.14 to 0.23 m too low on its wheels. 15 cars
    # have a negative y, where their floor is: VW_BEETLE_68's -0.158 (floor -0.143 to
    # -0.169) puts its ground 0.316 m down, where its arches centre, and gamedb.slt's own
    # ride height for it is 0.314 with y 0 (5 more of the 15 have y folded into the gamedb's
    # ride height the same way). The 9 with a positive y (+0.024 to +0.031: the Veyron 09,
    # Z4 11, Furai) have their floors below y = 0, not at y, and raised by it the Furai's
    # body would reach 8 mm into the ground; their y is left out (research/wheels.md, "Body
    # height and wheelbase", #406).
    ride_height: float = 0.0
    rear_track_outer: float | None = None  # MAXData RearTrackOuter (None: as the front)
    # The tyre's centre in the wheel model's frame. (0, 0, 0) on nearly every car; the
    # wheel is turned about it, not about the model's origin (tyre_centre).
    tyre_centre: tuple[float, float, float] = (0.0, 0.0, 0.0)
    # FH4 LM/RM spindle outer track and longitudinal position in model space.
    middle_axle: tuple[float, float] | None = None
    # Nominal tyre widths used by ForzaTech (FH1 0x8265CD20) to anchor hubs at
    # (TrackOuter - W_nom) / 2 even when the drawn wheel mesh stays unscaled (None on FM4/FH1).
    anchor_front_width: float | None = None
    anchor_rear_width: float | None = None

    @property
    def track(self) -> float:
        """Hub to hub, using the nominal anchor width when set, else the model's tyre width."""
        return self.track_outer - (self.anchor_front_width or self.tyre_width)


def _tyre_bounds(wheel_sections) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    subs = [(s, sub) for s in wheel_sections for sub in s.subsections if sub.lod > 0]
    tyres = [(s, sub) for s, sub in subs if sub.material in ("tire", "tyre")] or subs
    lod = min(sub.lod for _, sub in tyres)
    lo = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    hi = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    for s, sub in tyres:
        if sub.lod != lod:
            continue
        t_arr = sub_tri_array(sub)
        if not len(t_arr):
            continue
        pos = pool_arrays(s.vertices_for(sub))[0][np.unique(t_arr)]
        np.minimum(lo, pos.min(axis=0), out=lo)
        np.maximum(hi, pos.max(axis=0), out=hi)
    return (float(lo[0]), float(lo[1]), float(lo[2])), (float(hi[0]), float(hi[1]), float(hi[2]))


def tyre_size(wheel_sections) -> tuple[float, float]:
    """(radius, width) of the tyre in the wheel model's lowest non-zero LOD."""
    lo, hi = _tyre_bounds(wheel_sections)
    return ((hi[1] - lo[1]) / 2, hi[0] - lo[0])


def tyre_centre(wheel_sections) -> tuple[float, float, float]:
    """The centre of the tyre's bounding box in the wheel model's frame: the axle the
    wheel turns about. Within a millimetre of the origin on nearly every Forza wheel;
    TOY_6_Supra_05's sits 49 mm out and 80 mm down (its section offset), so drawn about
    the origin it hung 80 mm into the road and wobbled as it turned. Coordinates under
    1 mm count as 0."""
    lo, hi = _tyre_bounds(wheel_sections)
    centre = [(hi[k] + lo[k]) / 2 for k in range(3)]
    return tuple(0.0 if abs(c) < 0.001 else c for c in centre)


def gamedb_body(gamedb: Path, name: str) -> tuple[float, float, float, float, float, float] | None:
    """(wheelbase, front track outer, wheelbase midpoint z, body bottom y, ride height, rear
    track outer) from a game's gamedb.slt: Data_CarBody row Data_Car.Id * 1000
    (ModelWheelbase, ModelFrontTrackOuter, BottomCenterWheelbasePosZ and y, the mean of
    ModelFront/RearStockRideHeight, ModelRearTrackOuter). Every roster car has its row in its
    own game's gamedb."""
    import sqlite3

    db = sqlite3.connect(f"file:{Path(gamedb).as_posix()}?mode=ro", uri=True)
    try:
        row = db.execute(
            "SELECT b.ModelWheelbase, b.ModelFrontTrackOuter, b.BottomCenterWheelbasePosZ, "
            "b.BottomCenterWheelbasePosy, (b.ModelFrontStockRideHeight + b.ModelRearStockRideHeight) / 2, "
            "b.ModelRearTrackOuter "
            "FROM Data_Car c JOIN Data_CarBody b ON b.Id = c.Id * 1000 "
            "WHERE lower(c.MediaName) = lower(?)",
            (name,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return tuple(row) if row and row[0] else None


def cached_gamedb(folder: Path) -> Path | None:
    """The car's game's gamedb.slt in the cache (<cache>/<game>/gamedb.slt next to
    <cache>/<game>/<car>; FM4's with the DLC packs' rows when written, fm4_dlc.beside), or None."""
    from dsfforza.build import fm4_dlc

    path = fm4_dlc.beside(folder)
    return path if path.exists() else None


_FIT_CACHE: dict = {}
_FIT_CACHE_MAX = 128
_DIMS_CACHE: dict = {}
_DIMS_CACHE_MAX = 32


def better_arch_fit(there: tuple[float, float], here: tuple[float, float]) -> bool:
    """Whether ``there`` fits the car's arches better than ``here`` (each ``(violation_m,
    alignment_m)``): strictly smaller physical containment violation (3D body penetration
    plus fender protrusion), breaking ties by strictly smaller alignment offset to the arch
    opening. Non-finite inputs and exact ties keep ``here`` (MAXData.xml)."""
    import math

    if not all(math.isfinite(x) for x in (*there, *here)):
        return False
    if there[0] != here[0]:
        return there[0] < here[0]
    return there[1] < here[1]


def _arch_fit_wheels(
    car: ForzaCar,
    gamedb,
    mid_z: float,
    wheelbase: float,
    track: tuple,
    ride_height: float,
    radius: float,
    width: float,
) -> tuple[tuple[float, float | None, float | None], ...]:
    """Per-wheel ``(gap, lateral, dy)`` readings on Forza's LOD 1 body for one 4-wheel pose."""
    import numpy as np

    from dsfforza.convert.forza2dsf.wheels import arch_fit_wheel, axle_fits, axle_tyres

    body_key = (id(car.body), len(car.body), str(gamedb) if gamedb else "", round(radius, 6), round(width, 6))
    key = (
        *body_key,
        str(car.folder),
        car.name,
        round(mid_z, 5),
        round(wheelbase, 5),
        tuple(round(t, 5) for t in track),
        round(ride_height, 5),
    )
    if key in _FIT_CACHE:
        return _FIT_CACHE[key]
    cached_body = car.__dict__.get("_arch_body_cache")
    if cached_body is not None and cached_body[0] == body_key:
        _, tris, bounds, tri_edges, fits, wheel_cache = cached_body
    else:
        from dsfforza.formats import carbin

        lod = min((sub.lod for s in car.body for sub in s.subsections if sub.lod > 0), default=1)
        parts = []
        for s in car.body:
            for sub in s.subsections:
                if sub.lod != lod:
                    continue
                pos = carbin.pool_arrays(s.vertices_for(sub))[0]
                t = sub.tri_array()
                if len(t):
                    parts.append(pos[t])
        tris = np.concatenate(parts) if parts else np.zeros((0, 3, 3), dtype=np.float64)
        bounds = (tris.min(axis=1), tris.max(axis=1)) if len(tris) else None
        if len(tris):
            e0 = tris[:, 1] - tris[:, 0]
            e1 = tris[:, 2] - tris[:, 1]
            e2 = tris[:, 0] - tris[:, 2]
            tri_edges = np.sqrt(
                np.maximum(
                    np.maximum((e0 * e0).sum(axis=1), (e1 * e1).sum(axis=1)),
                    (e2 * e2).sum(axis=1),
                )
            )
        else:
            tri_edges = np.empty(0, dtype=np.float64)
        fits = axle_fits(radius, width, axle_tyres(car.name, [gamedb] if gamedb else []))
        wheel_cache: dict = {}
        car.__dict__["_arch_body_cache"] = (body_key, tris, bounds, tri_edges, fits, wheel_cache)
    readings = []
    for k, axle in enumerate(("front", "rear")):
        r, w = radius * fits[axle][1], width * fits[axle][0]
        z = mid_z + (-1 if axle == "front" else 1) * wheelbase / 2  # Forza's front is at -z
        for side in (1.0, -1.0):
            cx = side * (track[k] - w) / 2
            cy = -ride_height + r
            wkey = (cx, cy, z, r, w, side)
            reading = wheel_cache.get(wkey)
            if reading is None:
                centre = np.array([cx, cy, z])
                reading = arch_fit_wheel(tris, centre, r, w, side, bounds=bounds, tri_edges=tri_edges)
                wheel_cache[wkey] = reading
            readings.append(reading)
    result = tuple(readings)
    _FIT_CACHE[key] = result
    while len(_FIT_CACHE) > _FIT_CACHE_MAX:
        del _FIT_CACHE[next(iter(_FIT_CACHE))]
    return result


def compare_arch_wheel_fits(
    there_wheels: tuple[tuple[float, float | None, float | None], ...],
    here_wheels: tuple[tuple[float, float | None, float | None], ...],
) -> tuple[bool, tuple[float, float], tuple[float, float]]:
    """Compare two 4-wheel poses over equivalent evidence: arch coverage first (a pose that
    detects strictly more arches wins), then 3D body penetration over all 4 wheels plus
    fender protrusion on shared arches, breaking ties by lateral/vertical alignment on shared
    arches."""
    import math

    h_viol = t_viol = h_align = t_align = 0.0
    h_cov = t_cov = 0
    for (hg, hl, hdy), (tg, tl, tdy) in zip(here_wheels, there_wheels):
        if math.isfinite(hg) and hg < 0:
            h_viol += -hg
        if math.isfinite(tg) and tg < 0:
            t_viol += -tg
        if hl is not None:
            h_cov += 1
        if tl is not None:
            t_cov += 1
        if hl is not None and tl is not None:
            if hl > 0:
                h_viol += hl
            if tl > 0:
                t_viol += tl
            h_align += abs(hl)
            t_align += abs(tl)
        if hdy is not None and tdy is not None:
            h_align += abs(hdy)
            t_align += abs(tdy)
    here_score = (h_viol, h_align)
    there_score = (t_viol, t_align)
    if t_cov != h_cov:
        return t_cov > h_cov, there_score, here_score
    return better_arch_fit(there_score, here_score), there_score, here_score


def arch_fit(
    car: ForzaCar,
    gamedb,
    mid_z: float,
    wheelbase: float,
    track: tuple,
    ride_height: float,
    radius,
    width,
) -> tuple[float, float]:
    """Physical wheel-to-arch misfit ``(violation_m, alignment_m)`` over all four wheels on the
    Forza body (LOD 1, the exterior's) at Forza's static pose, with Data_Car's tyre sizes
    (``axle_fits``)."""
    import math

    violation = 0.0
    alignment = 0.0
    for gap, lateral, dy in _arch_fit_wheels(car, gamedb, mid_z, wheelbase, track, ride_height, radius, width):
        if math.isfinite(gap) and gap < 0:
            violation += -gap
        if lateral is not None:
            if lateral > 0:
                violation += lateral
            alignment += abs(lateral)
        if dy is not None:
            alignment += abs(dy)
    return (violation, alignment)


_DEFAULT_ARCH_FIT = arch_fit


def _maxdata_and_db_keys(car: ForzaCar, gamedb: Path | None):
    db_key = None
    if gamedb is not None:
        try:
            p = Path(gamedb)
            st = p.stat()
            db_key = (str(p.resolve()), st.st_size, st.st_mtime_ns)
        except OSError:
            db_key = str(gamedb)
    md_path = find_file(car.folder, "Physics/MAXData.xml")
    if md_path is not None:
        try:
            md_key = md_path.read_bytes()
        except OSError:
            md_key = None
    else:
        md_key = None
    return db_key, md_key


def _lookup_dims_cache(car: ForzaCar, gamedb: Path | None, *, fit_arches: bool):
    db_key, md_key = _maxdata_and_db_keys(car, gamedb)
    inst_key = (id(car.body), id(car.wheel), db_key, md_key, bool(fit_arches))
    inst_cache = car.__dict__.get("_car_dims_cache")
    if inst_cache is not None and inst_key in inst_cache:
        return inst_cache[inst_key], inst_key, None
    stat = car.__dict__.get("_carbin_stat")
    wheel_stat = car.__dict__.get("_wheel_carbin_stat")
    mod_key = (
        (stat, wheel_stat, db_key, md_key, bool(fit_arches), len(car.body), len(car.wheel))
        if (stat is not None and wheel_stat is not False)
        else None
    )
    if mod_key is not None and mod_key in _DIMS_CACHE:
        _DIMS_CACHE[mod_key] = _DIMS_CACHE.pop(mod_key)
        return _DIMS_CACHE[mod_key], inst_key, mod_key
    return None, inst_key, mod_key


def _store_dims_cache(car: ForzaCar, inst_key, mod_key, result: CarDims) -> None:
    car.__dict__.setdefault("_car_dims_cache", {})[inst_key] = result
    if mod_key is not None:
        _DIMS_CACHE[mod_key] = result
        while len(_DIMS_CACHE) > _DIMS_CACHE_MAX:
            del _DIMS_CACHE[next(iter(_DIMS_CACHE))]


def car_dims(car: ForzaCar, gamedb: Path | None = None, *, fit_arches: bool = True) -> CarDims:
    """Wheel placement data. `gamedb`: the car's game's gamedb.slt (default: the cached
    one, cached_gamedb).

    - Wheelbase and its midpoint: gamedb.slt Data_CarBody (ModelWheelbase,
      BottomCenterWheelbasePosZ), else Physics/MAXData.xml. The two agree on 536 of the 573
      roster cars; where they don't, the body's arches centre on the gamedb's hubs (35 cars:
      AST_V8Vantage_77's front arches 78 mm ahead of MAXData's hubs, 11 of the gamedb's;
      PAG_Huayra_12, SAL_S7_04, BUS_TOUR_12 and CIT_C1_11, which carries PEU_107_11's
      MAXData.xml, 90 to 380 mm off MAXData's, within 15 of the gamedb's). The handling's
      wheelbase (VO3D p392, the hubs' on every vanilla car) is the gamedb's too
      (research/wheels.md, "Body height and wheelbase", #406).
    - Track and ride height: MAXData.xml (<Misc FrontTrackOuter RearTrackOuter
      Front/RearStockRideHeight>, the ride height the mean of both, plus a negative
      BottomCenterWheelbasePos.y: CarDims.ride_height), or the gamedb's (ModelFront/
      RearTrackOuter, the ModelStockRideHeights) when its wheels fit the car's own arches
      better physically (`compare_arch_wheel_fits`, `better_arch_fit`: higher arch coverage
      first, then strictly smaller body penetration + fender protrusion with zero tie
      tolerance, breaking exact ties by smaller lateral + vertical offset from the arch
      opening; a tie keeps MAXData.xml). Neither source fits every car: SAL_S7_04's
      MAXData.xml is another car's (track 1.613 against the gamedb's 1.935, tyres 0.16 m
      inboard and 0.13 m low), while the gamedb's track puts AUD_A4Avant_04's tyres 30 mm
      outside its fenders and its ride height lifts CHR_JeepGCSRT8_12's body 110 mm above its
      arches (research/wheels.md, "Track and ride height per car", #417, #526).
    Tyre radius, width and centre always come from the car's own wheel model.

    A wheel model whose tyre sits off its origin along the car (z): Forza draws the model
    unturned at each hub, so its tyres stand that far behind the physics' hubs and the
    arches are cut round them (the five Commodore VE race cars' tyres 0.300 m behind their
    origin). The gamedb's midpoint is already there; MAXData's is the physics' hub, so
    without a gamedb row the tyre centre's z is added. The converter turns the wheel about
    the tyre's centre (tyre_centre), so it takes the hubs to the tyres. Across (x) and up (y)
    the tyre stays on the hub: TOY_6_Supra_05's, MER_ML63AMG_09's and VW_BEETLE_68's arches
    centre on the hub, not on their models' offsets."""
    gamedb = gamedb if gamedb is not None else cached_gamedb(car.folder)
    use_cache = arch_fit is _DEFAULT_ARCH_FIT
    if use_cache:
        cached, inst_key, mod_key = _lookup_dims_cache(car, gamedb, fit_arches=fit_arches)
        if cached is not None:
            return cached
    else:
        inst_key = mod_key = None
    lo, hi = _tyre_bounds(car.wheel)
    radius, width = (hi[1] - lo[1]) / 2, hi[0] - lo[0]
    centre = tuple(0.0 if abs(c) < 0.001 else c for c in ((hi[k] + lo[k]) / 2 for k in range(3)))
    body = gamedb_body(gamedb, car.name) if gamedb is not None and Path(gamedb).exists() else None
    maxdata = find_file(car.folder, "Physics/MAXData.xml")
    if maxdata is not None:
        misc = ET.parse(maxdata).getroot().find("Misc")
        bottom = misc.find("BottomCenterWheelbasePos")
        ride = [float(misc.get(k)) for k in ("FrontStockRideHeight", "RearStockRideHeight") if misc.get(k)]
        ride_height = (sum(ride) / len(ride) if ride else 0.0) - min(0.0, float(bottom.get("y") or 0.0))
        track = (float(misc.get("FrontTrackOuter")), float(misc.get("RearTrackOuter") or misc.get("FrontTrackOuter")))
        m_wheelbase = float(misc.get("Wheelbase"))
        m_mid_z = -float(bottom.get("z")) + centre[2]
        if body is not None:
            wheelbase, mid_z, source = body[0], body[2], f"MAXData.xml, {Path(gamedb).name} wheelbase"
            own = ((body[1], body[5] or body[1]), (body[4] or 0.0) - min(0.0, body[3] or 0.0))
            if (
                fit_arches
                and max(abs(own[0][0] - track[0]), abs(own[0][1] - track[1]), abs(own[1] - ride_height)) > 0.0005
            ):
                # Evaluate each source at its own coherent 4-wheel pose (including its own
                # wheelbase and midpoint) so donor/wrong-car MAXData.xml files (e.g. ASC_KZ1R_12,
                # PAN_51_Esperante_05, POR_045_GT3RSR_11) are not rescued by Data_CarBody's hubs.
                if arch_fit is _DEFAULT_ARCH_FIT:
                    here_w = _arch_fit_wheels(car, gamedb, m_mid_z, m_wheelbase, track, ride_height, radius, width)
                    there_w = _arch_fit_wheels(car, gamedb, mid_z, wheelbase, own[0], own[1], radius, width)
                    pick_db, there, here = compare_arch_wheel_fits(there_w, here_w)
                else:
                    here = arch_fit(car, gamedb, m_mid_z, m_wheelbase, track, ride_height, radius, width)
                    there = arch_fit(car, gamedb, mid_z, wheelbase, own[0], own[1], radius, width)
                    pick_db = better_arch_fit(there, here)
                if pick_db:  # the gamedb's wheels fit the arches better: its track and ride height
                    track, ride_height = own
                    source = (
                        f"{Path(gamedb).name} Data_CarBody (track and ride height: "
                        f"violation {there[0] * 1000:.0f} mm / alignment {there[1] * 1000:.0f} mm, "
                        f"MAXData.xml {here[0] * 1000:.0f} / {here[1] * 1000:.0f} mm)"
                    )
        else:
            wheelbase, mid_z, source = m_wheelbase, m_mid_z, "MAXData.xml"
        result = CarDims(wheelbase, mid_z, track[0], radius, width, source, ride_height, track[1], centre)
    elif body is not None:
        wheelbase, track, mid_z, y, ride, rear = body
        source = f"{Path(gamedb).name} Data_CarBody"
        result = CarDims(
            wheelbase, mid_z, track, radius, width, source, (ride or 0.0) - min(0.0, y or 0.0), rear, tyre_centre=centre
        )
    else:
        raise ValueError(f"{car.name}: no Physics/MAXData.xml and no gamedb Data_CarBody row")
    if use_cache:
        _store_dims_cache(car, inst_key, mod_key, result)
    return result
