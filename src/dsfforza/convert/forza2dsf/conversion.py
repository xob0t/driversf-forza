"""One conversion: ConvertOptions and convert(), which rebuilds a car's full, exterior and
interior entries in memory."""

from __future__ import annotations

import os
import struct
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from dsfforza.convert import HD_ATLAS_SIZE
from dsfforza.convert.forza2dsf.builder import SHARED_EXTERIOR, Builder, NewSub
from dsfforza.convert.forza2dsf.car import CarDims, ForzaCar, tyre_centre, tyre_size
from dsfforza.convert.forza2dsf.entry import (
    REAR_PART_RADIUS,
    REAR_PART_WIDTH,
    HostWheels,
    fit_wheel_collision,
    host_wheels,
    lights_template,
    patch_hubs,
    rebuild_drsp,
    rebuild_modl,
    split_rear_wheel,
    split_wheel_hubs,
)
from dsfforza.convert.forza2dsf.geometry import add_geometry
from dsfforza.convert.forza2dsf.lamp_lods import draw_body
from dsfforza.convert.forza2dsf.materials import (
    DEFAULT_LODS,
    DEFAULT_SHADOW_LOD,
    EXTERIOR_MASK,
    MATERIAL_LAYOUT,
    NONR_LIMIT,
    PAINT_UV,
    SHADOW_MASK,
)
from dsfforza.convert.forza2dsf.vertices import Placement, body_skies, host_glass_links, interior_glass_skin
from dsfforza.convert.forza2dsf.wheels import (
    axle_fits,
    axle_tyres,
    brake_rotor_section,
    wheel_arches,
    wheel_blur_section,
    wheel_lod,
)
from dsfforza.formats.chnk import Entry, entry_size
from dsfforza.formats.vehicle_mesh import child, payload

# --- one conversion -----------------------------------------------------------------


@dataclass
class ConvertOptions:
    lods: dict[int, int] = field(default_factory=lambda: parse_lods(DEFAULT_LODS))
    shadow_lod: int = DEFAULT_SHADOW_LOD
    exterior_lod: int = 1
    host_axle_mid: float | None = None  # None: from the host's wheel table (Desanne 0.1155)
    skip_full: bool = False
    # Only the full entry, as the whole conversion leaves it: no exterior entry and no
    # interior conversion (the cockpit's edits of the full entry's UPVH and VO3D stay), for
    # a size check before the rest is converted (port_car's LOD retries).
    full_only: bool = False
    keep_host_materials: bool = False
    # A host with one wheel part for both axles gets a rear wheel part (split_rear_wheel) when
    # the rear tyre differs from the front (REAR_PART_RADIUS, REAR_PART_WIDTH).
    split_rear_wheel: bool = True
    textures: str | None = None  # None or "replace"
    atlas_size: tuple[int, int] | None = None
    merge_submodels: bool = False
    uid_seed: bytes | None = None  # 4 bytes; random when None
    # Interior entry (N+1000) from <car>_cockpit.carbin, steering wheel hinge,
    # gauges, mirrors and head camera moved to the Forza cockpit (src/dsfforza/convert/cockpit/).
    cockpit: bool = False
    cockpit_opts: object = None  # cockpit.CockpitOptions; defaults when None
    # The clean exterior draws the cockpit carbin's cabin (Forza's LOD 0) with the interior
    # entry's materials instead of the main carbin's LOD-1 cabin (cockpit.chase, #429).
    chase_cabin: bool = True
    # The size checks of the clean exterior: VEHC entry -> problems ([] when it fits);
    # port_car's check_entry for kind 2, the checks that would otherwise step the whole
    # exterior to a coarser LOD. None: no check, the whole cabin.
    exterior_check: Callable | None = None
    # Retry the rejected cabins in a smaller encoding after finding a fallback.
    recover_cabin: Callable | None = None
    # Why the host is the same vehicle as the Forza car (host_select.same_vehicle),
    # or None. When Forza's cockpit carbin is a placeholder (cockpit.is_stub), such a
    # host keeps its own vanilla interior (cockpit, gauges, wheel, hands, head camera)
    # instead of the main carbin's low-detail cabin (research/cockpit.md).
    same_vehicle_host: str | None = None
    gamedbs: list = field(default_factory=list)  # for CameraOverrides (eye point)
    # Bind windscreen/rear-window glass to the host's glass-panel records like
    # vanilla glass (host_glass_links) instead of the chassis. Off by default
    # until tested in game.
    glass_links: bool = False
    # Working lamps (src/dsfforza/convert/lights.py): lamp triangles carry their light in vertex
    # semantic 9 byte 2, with matching UPVH leaves and table entries.
    lights: bool = True
    # Factory paint palette (src/dsfforza/convert/paint.py): the host's SPSR colours replaced by
    # the car's gamedb.slt Combo_Colors (gamedb from gamedbs, else next to the car).
    paint: bool = True
    # Vanilla-like damage (src/dsfforza/convert/damage/): body triangles on the host's panels
    # (semantic 9), crush targets (semantic 12), per-panel MODL parts, panel
    # hinges/bodies/collision moved onto the Forza panels. Default False for single-car
    # port_car unless --damage is passed; port_batch enables --damage by default.
    damage: bool = False
    damage_opts: object = None  # damage.DamageOptions; defaults when None
    # Licence plates (src/dsfforza/convert/plates.py): the vanilla DSF plate (shared paint atlas)
    # on the Forza car's plate recess / mounting face, at each end the host has
    # a plate, on the panel under it. Forza `numberplate` quads are replaced.
    plates: bool = True
    # Exhaust markers (src/dsfforza/convert/exhaust.py): the host's role-0x4D markers (smoke,
    # backfire, the exhaust sound) moved onto the Forza tailpipes, one per tip, up to 4.
    exhaust: bool = True
    # Wheel speed blur (wheel_blur_section): a disc over each wheel's rim face that fades in as
    # the wheel spins, like vanilla wheels' spoke discs.
    wheel_blur: bool = True
    # Brake rotors (brake_rotor_section): Forza's front and rear rotor in the wheel parts, behind
    # the spokes, at the finest wheel LODs. True/"full" keeps source geometry, "plain" simplifies
    # rotors larger than plain_rotor when an entry hits DSF limits, False/"none" omits rotors.
    brake_rotors: bool | str = True
    brake_calipers: bool = True
    # The archive's shared GLOBAL_Wheel_Blur_SpokeDisc MACOs ({uid: Entry},
    # dsf_materials.shared_macos): with them and --textures the disc draws Forza's own
    # spinning-wheel picture; without, the shared disc and its texture.
    blur_materials: dict | None = None
    # The archive's shared GLOBAL_Glass(_LOD1) MACOs ({uid: Entry}, dsf_materials.shared_macos):
    # with them and --textures, lamp lenses/covers render natively via custom SSIC GPCH shaders.
    glass_materials: dict | None = None
    # Per-car scratch cache shared across LOD/rotor retry attempts in port_car.build_car.
    retry_cache: dict | None = None
    # Optional size check of the full entry: when non-empty (and interior/exterior already
    # fit on an earlier attempt), convert() stops before rebuilding interior/exterior.
    full_check: Callable | None = None
    # Host vehicle's VSCT byte +3 occupant rig selector (Driver.exe 0x00567FB9 switch:
    # 0 DriverSport, 1/2 DriverSaloon, 3 DriverTruck, 4 DriverSport_t); None = DriverSport.
    occupant_rig: int | str | None = None
    # Source mesh groups relative to the placed car, with the donor's native controller.
    active_aero: Callable | None = None
    # Opt-in host-free UPVH + MODL skeleton generation from Forza geometry + 266 Desanne
    # structural schema (src/dsfforza/convert/damage/hierarchy_gen.py, #903).
    host_free_hierarchy: bool = False
    pod_camera_db: Path | None = None  # host-free handling replaces the template VO3D after cockpit fitting
    # Synthesized VO3D for host-free builds so FH4 backing recession reads the car's final
    # p542/p583 camera envelope rather than template 266's VO3D (#1140).
    backing_camera_vo3d: bytes | None = None


def parse_lods(text: str) -> dict[int, int]:
    return {int(m): int(lod) for m, lod in (pair.split(":") for pair in text.split(","))}


def _remap_panel_bindings(moved, brakes, host_cp, skin: dict[str, bytes], report: dict) -> None:
    """Update pre-DamagePlan panel bindings (brake calipers, steering wheel and
    section skins) after DamagePlan.plan_mirrors renumbers UPVH part records."""
    if brakes is not None:
        brakes.mounts = {
            corner: replace(hub, slot=int(moved[0, hub.slot]), model=int(moved[1, hub.model]))
            for corner, hub in brakes.mounts.items()
        }
        report["brake_calipers"] = brakes.report()
    if host_cp is not None:
        ws = host_cp.wheel_skin
        host_cp.wheel_skin = bytes((int(moved[0, ws[0]]), int(moved[1, ws[1]]), ws[2], ws[3]))
    for name, raw in list(skin.items()):
        skin[name] = bytes((int(moved[0, raw[0]]), int(moved[1, raw[1]]), raw[2], raw[3]))


def _rear_wheel_for_lods(scene, lods):
    # A retry can choose another wheel LOD. Only split for an FH4 rotor
    # difference if this attempt draws it (research/fh4-tyres.md).
    rotor_lods = getattr(scene, "rear_wheel_lods", None)
    if rotor_lods is not None and rotor_lods.isdisjoint(lods):
        return None
    return getattr(scene, "rear_wheel", None)


def _side_wheels(car, rear, lods):
    """Fork only the actual axle template for this attempt. FH4 rotors are already in it."""
    from dsfforza.convert import fh4_spinners

    sides = {}
    for corner, spinner in getattr(car.scene, "right_spinners", {}).items():
        wheel = (rear or car.wheel) if corner == "RR" else car.wheel
        drawn = {wheel_lod(wheel, lod) for lod in lods}
        if (section := fh4_spinners.substitute(wheel, spinner, drawn)) is not None:
            sides[corner] = [section]
    return sides


def _emblem_wheel_fits(front_wheel, rear_wheel, sides, front_fit, front_centre, rear_fit, rear_centre):
    """Per-section wheel_point fit tuples for FH4 wheel-emblem grid clearance (#984)."""
    front = (*front_fit, *front_centre)
    rear = (*rear_fit, *rear_centre)
    out = {id(s): front for s in front_wheel}
    if rear_wheel is not None:
        out.update({id(s): rear for s in rear_wheel})
    for corner, wheel in sides.items():
        out[id(wheel[0])] = rear if corner == "RR" else front
    return out


def _part_arch(arches, axles, sides, kind, part):
    axle = axles.get((kind, part), "both")
    arch = arches[axle]
    if axle == "both" or not any(k == kind and axles[k, p] == axle for k, p in sides):
        return arch
    # wheel_arches builds each pair in DSF +X, -X order (left, right).
    return replace(arch, hubs=(arch.hubs[1 if (kind, part) in sides else 0],))


def _plan_fm4_popups(car, place, donor_upvh: bytes, log):
    """Try exact pure-hinge 0x4C48 recovery for FM4 (<base>down, <base>up) pairs first;
    fall back to static 0x4C53 mesh-pair swap (attaching <base>up to car.body) otherwise."""
    from dsfforza.convert import active_aero
    from dsfforza.formats import upvh as _upvh

    donor_h = _upvh.parse(donor_upvh)
    has_front = sum(1 for r in donor_h.records if r.type == 1 and r.role == 37) == 1
    if not has_front:
        return car, (), (), ()
    max_slot = max((r.slot for r in donor_h.records), default=-1)
    max_vis_model = max(
        (r.model for r in donor_h.records if r.type == 1 and struct.unpack_from("<H", r.raw, 0x32)[0] != 0),
        default=-1,
    )
    max_model = max((r.model for r in donor_h.records), default=-1)
    cand_hinges = active_aero.popup_mesh_pair_groups(car.sections, car.body, place, donor_upvh, car.folder)
    if (
        cand_hinges
        and max_slot + len(cand_hinges) < 32
        and max_vis_model + 1 < 32
        and max_model + 1 < 64
        and donor_h.counts["hinges"] + len(cand_hinges) <= 32
    ):
        log(
            "pop-up hinge: derived pure-hinge 0x4C48 tracks for "
            + ", ".join(s for g in cand_hinges for s in g.sections)
        )
        return car, cand_hinges, (), ()
    cand_down, cand_up = active_aero.popup_swap_pairs(car.sections, car.body, car.folder)
    if cand_down and cand_up and max_slot + 2 < 32 and max_vis_model + 1 < 32:
        up_by_name = {s.name: s for s in car.sections if s.name in cand_up}
        up_secs = [up_by_name[n] for n in cand_up if n in up_by_name]
        if len(up_secs) == len(cand_up):
            car = replace(car, body=[*car.body, *up_secs])
            log(f"pop-up swap: paired {list(cand_down)} <-> {list(cand_up)}")
            return car, (), cand_down, cand_up
    return car, (), (), ()


def _bind_cockpit_popup_sections(cf, dmg) -> None:
    """Populate `PopupPanel.section` from `dmg.independent` so kind-1 cockpit conversion
    resolves both cockpit-carbin and shell-resident 0x4C48 pop-up pods by exact section name."""
    if dmg is None or dmg.independent is None or not cf.popup_panels:
        return
    pair_to_sec = {
        pair: group.sections[0] for pair, group in dmg.independent.groups.items() if len(group.sections) == 1
    }
    cf.popup_panels = tuple(
        replace(p, section=pair_to_sec[(p.slot, p.model)])
        if p.section is None and (p.slot, p.model) in pair_to_sec
        else p
        for p in cf.popup_panels
    )


def _read_host_glass_links(stream, full: Entry, opts: ConvertOptions) -> dict[str, bytes] | None:
    # install_host_free_hierarchy replaces UPVH while the template mesh still
    # carries its original model indices, even without damage (#1242).
    if not opts.glass_links or opts.host_free_hierarchy or (opts.damage and opts.skip_full):
        return None
    return host_glass_links(stream, full)


def _interior_glass_bindings(dmg, car: ForzaCar, opts: ConvertOptions, host_links):
    """Return section skins and per-face redirects for the cockpit and its shell."""
    if dmg is None:
        return {}, None if opts.host_free_hierarchy else host_links

    from dsfforza.convert.damage.host import glass_name

    # Match DamagePlan._geometry. Host front/rear redirects override the
    # assigned s9 even on crack and shard overlays, and the template's model
    # numbers need not be glass records in the finished UPVH (#1242).
    skin = interior_glass_skin(dmg, car, opts)
    # The cockpit and shell can keep panes omitted by every selected full
    # LOD (PAN_11_LMP_03 lexanF, NIS_Micra_11 glassR). DamagePlan.assignment
    # already computes the finest body LOD before assigning coarser ones.
    missing = {glass_name(s.name) for s in car.body if s.name not in skin} & {"glassf", "glassr"}
    if missing:
        finest = min((sub.lod for s in car.body for sub in s.subsections if sub.lod > 0), default=None)
        if finest is not None:
            fine_opts = replace(opts, lods=dict.fromkeys(opts.lods, finest))
            for name, binding in interior_glass_skin(dmg, car, fine_opts).items():
                if glass_name(name) in missing:
                    skin.setdefault(name, binding)

    if car.scene is None:
        return skin, None
    from dsfforza.convert import fh4_doors, fh4_glass

    doors = fh4_glass.cabin_panes(dmg, car.scene.door_panes)
    skin.update(doors)
    if getattr(car.scene, "door_bones", None):
        fh4_doors.cabin_door_glass(dmg, car, skin)
    return skin, doors or None


def _interior_bonnet_binding(dmg, car: ForzaCar) -> tuple[bytes | None, frozenset[tuple]]:
    """Return `(bonnet_s9, lid_owners)` for DriverEye kind-1 bonnet binding (#1303).

    Binds only to an actual UPVH role-4 bonnet panel (matching `DamagePlan.assignment`
    and `fh4.lid_accessories`, never falling back to role 37 front structure). For FH4
    scenes, `lid_owners` is the set of `(bone, transform)` keys uniquely owned by
    exterior `hooda`, so co-moving bonnet accessories follow role 4 while unrelated
    `body`/`light_cover`/interior geometry stays on `(0, 0)`.
    """
    if dmg is None:
        return None, frozenset()
    pair = dmg._first((4,))
    if pair is None:
        return None, frozenset()
    s9 = bytes((*dmg.bound(pair), 0, 1))
    if getattr(car, "scene", None) is None:
        return s9, frozenset()
    from collections import defaultdict

    from dsfforza.convert.fh4.lids import _LID_ROLES, LidSection

    owners: dict[tuple, set[int]] = defaultdict(set)
    for section in car.body:
        if section.name in _LID_ROLES:
            for sub in section.subsections:
                if isinstance(sub, LidSection):
                    owners[sub.lid_bind[1:]].add(_LID_ROLES[section.name])
    return s9, frozenset(key for key, roles in owners.items() if roles == {4})


def _cabin_reports(report):
    """Snapshot the reports that follow a recovered exterior (including its link draws).

    Each cabin attempt replaces the exterior fields but reuses the suspension
    dictionary containing the full model. The draw records themselves are immutable.
    """
    return {key: report[key].copy() for key in ("exterior", "suspension") if key in report}


def convert(
    stream,
    full: Entry,
    exterior: Entry,
    car: ForzaCar,
    dims: CarDims,
    opts: ConvertOptions,
    log=print,
    interior: Entry | None = None,
) -> dict:
    """Replace the geometry of a host vehicle's full (kind 0) and clean exterior
    (kind 2) VEHC entries, in memory, with the Forza car. The entries are edited
    in place; leaves read from `stream` unless already edited. With
    opts.cockpit and the interior (kind 1) entry, the interior is rebuilt from
    the car's cockpit carbin too. Returns a report."""

    # The turn maps Forza z to -z, so the wheelbase midpoint (Forza z = mid_z, see
    # CarDims) lands at -mid_z + dz = axle_mid.
    # Forza ground (y = -ride_height) goes to the host's ground (hub y - tyre radius).
    # Hub height, axle midpoint and wheel parts are the host's own (host_wheels).
    def read_wheels() -> HostWheels:
        return host_wheels(
            payload(stream, child(child(full, "NONR"), "UPVH")),
            payload(stream, child(child(full, "NONR"), "MODL")),
            payload(stream, child(child(exterior, "NONR"), "MODL")),
            wheel_count=6 if dims.middle_axle else 4,
        )

    hw = read_wheels()
    seed = opts.uid_seed or os.urandom(4)
    # Per-axle wheel size. Forza draws its one wheel model at each axle's Data_Car tyre size
    # (research/wheels.md, "Wheel clearance"): the model matches the front tyre on most cars
    # (370Z, Veyron SS, M3) but not on 160 of 573 (FER_F151_11's is 0.393 m against a 0.340 m
    # tyre, SUZ_Liana_02's 0.248 against 0.298; Forza's thumbnails show the tyre size). So the
    # front wheels are scaled to the front tyre and the rear wheel part(s) to the rear tyre.
    # A host with one wheel part for both axles gets a rear copy of it first when the tyres
    # differ (split_rear_wheel; the Jaguar XKR's rear tyre is 42 mm taller than its front).
    # The hubs stand the front tyres on Forza's ground; the rear hubs go to the rear track and
    # up or down by the radius difference, so all four tyres stand on the same ground.
    # The ground the engine counts camera heights from stays the host's as shipped.
    from dsfforza.convert import vehicle_cameras

    camera_ground = vehicle_cameras.host_ground(
        payload(stream, child(child(full, "NONR"), "UPVH")), payload(stream, child(child(full, "NONR"), "VO3D"))
    )
    axle_mid = hw.axle_mid if opts.host_axle_mid is None else opts.host_axle_mid
    scene = getattr(car, "scene", None)
    tyres = scene.tyres if scene is not None else axle_tyres(car.name, opts.gamedbs)
    fits = axle_fits(dims.radius, dims.tyre_width, tyres)
    swapped = {lod: wheel_lod(car.wheel, lod) for lod in [*opts.lods.values(), opts.exterior_lod]}
    rear_wheel = _rear_wheel_for_lods(scene, swapped.values())
    want_rear_split = bool(
        opts.split_rear_wheel
        and (
            rear_wheel is not None
            or abs(dims.radius * (fits["rear"][1] - fits["front"][1])) > REAR_PART_RADIUS
            or abs(dims.tyre_width * (fits["rear"][0] - fits["front"][0])) > REAR_PART_WIDTH
        )
    )
    rear_split = None
    hf_gen = None
    if opts.host_free_hierarchy and not opts.skip_full:
        if dims.middle_axle:
            raise ValueError(f"{car.name}: --host-free-hierarchy does not support 6-wheel vehicles yet")
        from dsfforza.convert.damage import hierarchy_gen

        host_hub_y = hw.hub_y
        hf_place = Placement(
            dy=host_hub_y - dims.radius * fits["front"][1] + dims.ride_height, dz=axle_mid + dims.mid_z
        )
        hf_prefix = bytes([seed[0], seed[1], seed[2] ^ 0xA5, (seed[3] ^ 0x5A) & 0x7F])
        hf_db = next((Path(g) for g in opts.gamedbs if g and Path(g).exists()), None)
        hf_gen = hierarchy_gen.install_host_free_hierarchy(
            stream,
            full,
            exterior,
            interior,
            car,
            dims,
            hf_place,
            uid_prefix=hf_prefix,
            gamedb=hf_db,
            engine=getattr(opts.damage_opts, "engine", None),
            split_rear_wheel=want_rear_split,
            tyres=tyres,
            occupant_rig=opts.occupant_rig,
            retry_cache=opts.retry_cache,
            log=log,
        )
        # Keep the donor's front hub_y (not the mean of staggered front+rear generated hubs)
        # so place.dy and rear_hub_y stay aligned with the host VO3D ground height.
        hw = replace(read_wheels(), hub_y=host_hub_y)
    elif want_rear_split and not any(axle == "rear" for axle in hw.axles.values()):
        rear_split = split_rear_wheel(stream, full, exterior, seed[:3] + bytes([seed[3] ^ 0x66]))
        if rear_split is not None:
            hw = read_wheels()
            log(
                f"rear wheel part: the host's shared wheel part copied for the rear wheels "
                f"(full {rear_split['full'][0]} -> {rear_split['full'][1]}, exterior "
                f"{rear_split['exterior'][0]} -> {rear_split['exterior'][1]})"
            )
    # Independent parts require two resolved axle templates and both entries.
    # Loose disc rotors/calipers use an axle-wide bake and stay on the original route.
    sides = {}
    split_parts = {}
    if (
        getattr(scene, "right_spinners", None)
        and opts.textures
        and not opts.skip_full
        and opts.split_rear_wheel
        and interior is not None
        and not car.rotors
    ):
        sides = _side_wheels(car, rear_wheel, swapped)
        split_parts = split_wheel_hubs(
            stream, full, exterior, interior, seed, corners=tuple(sides), allow_empty=hf_gen is not None
        )
        if split_parts:
            hw = replace(read_wheels(), hub_y=host_hub_y) if hf_gen is not None else read_wheels()
            log(f"handed wheel spinners (full, exterior): {split_parts}")
        else:
            sides.clear()
    right_parts = {
        (kind, p): corner for corner, pair in split_parts.items() for kind, p in zip((0, 2), pair, strict=True)
    }
    # With one shared part (tyres alike, or no copy) the rear wheels are front-sized.
    split = any(axle == "rear" for axle in hw.axles.values())
    rear_fit = fits["rear"] if split else fits["front"]
    rear_radius, rear_width = dims.radius * rear_fit[1], dims.tyre_width * rear_fit[0]
    rear_centre = dims.tyre_centre
    if rear_wheel is not None:
        # FH4 paired rims and tyres are already morphed to the rear stock
        # size. Fit them from their own bounds, keeping the target size for
        # hub placement and collision. See research/fh4-tyres.md.
        if not split:
            raise ValueError(f"{car.name}: host cannot take an independent rear wheel")
        rear_centre = tyre_centre(rear_wheel)
        model_radius, model_width = tyre_size(rear_wheel)
        rear_fit = fits["rear"] = axle_fits(model_radius, model_width, tyres)["rear"]
    fits["both"] = fits["front"]
    front_radius, front_width = dims.radius * fits["front"][1], dims.tyre_width * fits["front"][0]
    place = Placement(dy=hw.hub_y - front_radius + dims.ride_height, dz=axle_mid + dims.mid_z)

    def part_fit(kind: int, part: int) -> tuple[float, ...]:
        # with the tyre's centre: some wheel models sit off their origin (TOY_6_Supra_05)
        axle = hw.axles.get((kind, part), "both")
        return (*fits[axle], *(rear_centre if axle == "rear" else dims.tyre_centre))

    rotor_cache: dict = {}
    recorded_rotors: set = set()

    def wheel_sections(kind: int, part: int, lod: int, finest: bool = True, *, record: bool = True) -> list:
        """car.wheel, plus the axle's brake rotor (brake_rotor_section) on the entry's finest
        LOD. One rotor section per (axle, fit, LOD), so entries drawing the same LOD share
        wheel_skies."""
        from dsfforza.convert.forza2dsf.wheels import PLAIN_ROTOR_MAX_TRIANGLES, _rotor_triangles

        if (kind, part) in right_parts:
            return sides[right_parts[kind, part]]
        axle = "rear" if hw.axles.get((kind, part)) == "rear" else "front"
        wheel = rear_wheel if rear_wheel is not None and axle == "rear" else car.wheel
        use_rotors = bool(opts.brake_rotors) and opts.brake_rotors != "none"
        rotor = car.rotors.get(axle) if use_rotors else None
        if not rotor or not finest:
            return wheel
        fit = part_fit(kind, part)
        key = (axle, fit, wheel_lod(wheel, lod))
        if key not in rotor_cache:
            want_plain = opts.brake_rotors == "plain" and len(_rotor_triangles(rotor)[0]) > PLAIN_ROTOR_MAX_TRIANGLES
            rotor_cache[key] = brake_rotor_section(
                rotor,
                key[2],
                fit,
                car_dir=car.folder if opts.textures else None,
                plain=want_plain,
            )
        section = rotor_cache[key]
        if record and section is not None and key not in recorded_rotors:
            recorded_rotors.add(key)
            tris = sum(len(sub.triangles()) for sub in section.subsections)
            report.setdefault("brake_rotors", {})[f"{axle} LOD {key[2]}"] = tris
            if not section.plain and tris > PLAIN_ROTOR_MAX_TRIANGLES:
                report["brake_rotors_simplifiable"] = True
            log(f"brake rotor ({axle}, LOD {key[2]}): {tris} triangles{' (plain disc)' if section.plain else ''}")
        return wheel if section is None else [*wheel, section]

    half_track = (dims.track_outer - (dims.anchor_front_width or front_width)) / 2
    rear_half_track = ((dims.rear_track_outer or dims.track_outer) - (dims.anchor_rear_width or rear_width)) / 2
    rear_hub_y = hw.hub_y + rear_radius - front_radius
    # patch_hubs' rest positions, in the same frame as the source body.
    arches = wheel_arches(
        car.body,
        place,
        (half_track, hw.hub_y, axle_mid + dims.wheelbase / 2),
        (rear_half_track, rear_hub_y, axle_mid - dims.wheelbase / 2),
    )
    log(
        f"{car.name}: {len(car.body)} vanilla body sections, wheelbase {dims.wheelbase:.3f}, "
        f"tyre radius {front_radius:.3f} (model {dims.radius:.3f}), track {2 * half_track:.3f} ({dims.source})"
    )
    if any(a != b for a, b in swapped.items()):
        log(
            "wheel LODs without a tyre, using the nearest that has one: "
            + ", ".join(f"{a} -> {b}" for a, b in sorted(swapped.items()) if a != b)
        )
    rcache = opts.retry_cache
    blur_disc = None
    if opts.wheel_blur:
        import dataclasses

        if rear_wheel is not None:
            rear_lods = {wheel_lod(rear_wheel, lod) for lod in swapped}
            rear_blur = wheel_blur_section(rear_wheel, rear_lods, rear_centre)
            if rear_blur is not None:
                rear_wheel = [*rear_wheel, rear_blur]
        for corner, wheel in sides.items():
            centre = rear_centre if corner == "RR" else dims.tyre_centre
            disc = wheel_blur_section(wheel, {wheel_lod(wheel, lod) for lod in swapped}, centre)
            if disc is not None:
                wheel.append(disc)
        blur_lods = set(swapped.values())
        blur_key = ("blur_disc", tuple(sorted(blur_lods)))
        if rcache is not None and blur_key in rcache:
            blur_disc = rcache[blur_key]
        else:
            blur_disc = wheel_blur_section(car.wheel, blur_lods, dims.tyre_centre)
            if rcache is not None:
                rcache[blur_key] = blur_disc
        if blur_disc is not None:
            car = dataclasses.replace(car, wheel=[*car.wheel, blur_disc])
            log(
                "wheel blur disc: "
                + ", ".join(
                    f"LOD {sub.lod} {'always (no sharp rim)' if sub.always else 'fades in'}"
                    for sub in blur_disc.subsections
                )
            )
    report: dict = {
        "placement": {
            "source": dims.source,
            "wheelbase": round(dims.wheelbase, 4),
            "track": round(2 * half_track, 4),
            "track_outer": round(dims.track_outer, 4),
            "tyre_radius": round(dims.radius, 4),  # the wheel model's
            "tyre_width": round(dims.tyre_width, 4),
            "tyre_centre": [round(c, 4) for c in dims.tyre_centre],
            "front_fit": [round(c, 4) for c in fits["front"]],
            "ground_radius": round(front_radius, 4),  # the hubs stand this far over Forza's ground
            "ride_height": round(dims.ride_height, 4),
            "mid_z": round(dims.mid_z, 4),
            "dy": round(place.dy, 4),
            "dz": round(place.dz, 4),
            "host_hub_y": round(hw.hub_y, 4),
            "host_axle_mid": round(axle_mid, 4),
            "host_wheel_parts": {"full": hw.full_parts, "exterior": hw.exterior_parts},
            "rear_wheel_part": rear_split,  # split_rear_wheel's copy, or None
            "rear_fit": [round(c, 4) for c in rear_fit],
            "rear_half_track": round(rear_half_track, 4),
            "rear_hub_y": round(rear_hub_y, 4),
            "tyres": tyres,
        }
    }

    if hf_gen is not None:
        report["host_free_hierarchy"] = hf_gen.report
    if right_parts:
        report["placement"]["spinner_parts"] = split_parts
    if rear_wheel is not None:
        report["placement"]["rear_model"] = {"radius": model_radius, "width": model_width, "centre": rear_centre}

    from dsfforza.convert.forza2dsf import calipers

    brakes = calipers.prepare(
        stream,
        full,
        exterior,
        interior,
        car,
        opts,
        seed,
        (half_track, hw.hub_y, axle_mid + dims.wheelbase / 2),
        (rear_half_track, rear_hub_y, axle_mid - dims.wheelbase / 2),
        dims.tyre_centre[0],
    )
    if brakes:
        report["brake_calipers"] = brakes.report()

    # FM4 mesh-pair pop-up headlamps (<base>down / <base>up, #122, #940):
    # try exact pure-hinge 0x4C48 recovery from the raw meshes first; only fall
    # back to static 0x4C53 swap (attaching <base>up before texture/material
    # planning) when pure-hinge derivation returns empty.
    popup_hinge_groups: tuple = ()
    swap_down_names: tuple[str, ...] = ()
    swap_up_names: tuple[str, ...] = ()
    if opts.damage and not opts.skip_full and car.body:
        donor_upvh = payload(stream, child(child(full, "NONR"), "UPVH"))
        car, popup_hinge_groups, swap_down_names, swap_up_names = _plan_fm4_popups(car, place, donor_upvh, log)
    swap_down_set = frozenset(swap_down_names)
    swap_up_set = frozenset(swap_up_names)

    tex_full = tex_ext = None
    layout = dict(MATERIAL_LAYOUT)  # this conversion's materials (no state shared between cars)
    if opts.textures:
        import dataclasses

        from dsfforza.convert import decals, dsf_materials
        from dsfforza.convert import forza_materials as fm

        lods = set(opts.lods.values()) | {opts.shadow_lod, opts.exterior_lod}
        cut_trim_hit = None
        if rcache is not None:
            for prev_lods, prev_up, val in rcache.get("_cut_trim_sets", ()):
                if lods <= prev_lods and prev_up == swap_up_set:
                    cut_trim_hit = val
                    break
        if cut_trim_hit is not None:
            body, cut, art = cut_trim_hit
            car = dataclasses.replace(car, body=body)
        else:
            body, cut, art = decals.prepare_body(car, lods)
            if cut or art:
                car = dataclasses.replace(car, body=body)
            if rcache is not None:
                rcache.setdefault("_cut_trim_sets", []).append((frozenset(lods), swap_up_set, (car.body, cut, art)))
        if cut:
            report["cutout"] = {k: {**v, "area": round(v["area"], 5)} for k, v in cut.items()}
            log(
                "alpha-tested decals cut to their mask: "
                + ", ".join(f"{k} {v['cut']} -> {v['made']}" for k, v in sorted(cut.items()))
            )
        if art:
            report["trim_art"] = {k: {**v, "area": round(v["area"], 5)} for k, v in art.items()}
            log(
                "trim artwork off the shared trim (metal/detail/grey/gloss): "
                + ", ".join(
                    f"{k} {v['triangles']} ({v['metal']}/{v['detail']}/{v['grey']}/{v['gloss']}, {v['area']:.3f} m2)"
                    for k, v in sorted(art.items())
                )
            )
        # the wheel LODs add_geometry will draw (wheel_lod)
        wheels = (car.wheel, set(swapped.values()))
        if rear_wheel is not None:
            wheels = ([*car.wheel, *rear_wheel], wheels[1] | {wheel_lod(rear_wheel, lod) for lod in swapped})
        tex_full, tex_ext = dsf_materials.prepare(
            stream,
            full,
            exterior,
            car.folder,
            car.body,
            lods,
            size=opts.atlas_size,
            log=log,
            interior_vehc=interior,
            uid_seed=seed,
            wheels=wheels,
            shared_rim=car.wheel if rear_wheel and getattr(scene, "rear_wheel_lods", None) else None,
            blur_materials=opts.blur_materials if opts.wheel_blur else None,
            # the fit each axle's rotor is drawn with (wheel_sections), for the blur ramp (#596)
            rotor_fits={"front": (*fits["front"], *dims.tyre_centre), "rear": (*rear_fit, *rear_centre)},
            brake_rotors=opts.brake_rotors,
            defer_dds=bool(opts.lights),
            retry_cache=rcache,
            glass_materials=opts.glass_materials,
        )
        layout.update(tex_full.layout)
        layout.update(tex_ext.layout)

    # Cockpit: fit the Forza cockpit and find the host's steering-wheel node first,
    # so the body's steering wheel can be skinned to it as well.
    cf = host_cp = None
    skin: dict[str, bytes] = {}

    def align_steering_wheel(target, onto: str) -> bool:
        """The main carbin's steering wheel (the chase views') moved, turned and scaled
        onto `target` (cockpit.align_main_wheel); False when it can't be fitted."""
        import dataclasses

        from dsfforza.convert import cockpit

        nonlocal car
        body, moved = [], False
        for section in car.body:
            if section.name == "steering_wheel":
                aligned, wheel_report = cockpit.align_main_wheel(section, target)
                report["main_steering_wheel"] = {**wheel_report, "onto": onto}
                log(
                    f"main-carbin steering wheel: moved {wheel_report.get('move')} m, turned "
                    f"{wheel_report.get('turn_deg')} deg, scaled {wheel_report.get('scale')} onto the "
                    f"{onto}" + (f" ({wheel_report['kept']}: kept)" if aligned is None else "")
                )
                moved = aligned is not None
                section = aligned or section
            body.append(section)
        car = dataclasses.replace(car, body=body)
        return moved

    if opts.cockpit:
        from dsfforza.convert import cockpit

        # Without a cockpit carbin, fit() builds the cabin from the main carbin.
        sections = car.scene.cockpit if car.scene is not None else cockpit.load_cockpit(car.folder, car.name) or []
        if interior is None or opts.skip_full:
            log("cockpit: needs the interior entry and the full entry; skipped")
        else:
            # The main carbin stands in for stub cockpit carbins and missing steering wheels.
            import dataclasses as _dc

            hd_dash = opts.cockpit_opts is not None and opts.cockpit_opts.atlas_size == HD_ATLAS_SIZE
            fit_key = ("cockpit_fit", hd_dash, opts.pod_camera_db)
            try:
                if rcache is not None and fit_key in rcache:
                    cached_fit = rcache[fit_key]
                    if isinstance(cached_fit, ValueError):
                        raise cached_fit
                    cf = _dc.replace(
                        cached_fit,
                        gauges=dict(cached_fit.gauges),
                        needles=dict(cached_fit.needles),
                        calibration=dict(cached_fit.calibration),
                        unturned=list(cached_fit.unturned),
                    )
                else:
                    cf = cockpit.fit(
                        sections,
                        car.name,
                        opts.gamedbs,
                        folder=car.folder,
                        main_sections=car.sections,
                        hd_dash=hd_dash,
                        pod_source=opts.pod_camera_db or payload(stream, child(child(full, "NONR"), "VO3D")),
                        rake_pose=car.scene.rake_pose if car.scene is not None else None,
                    )
                    if car.scene is not None:
                        for family, (gauge, calibration) in car.scene.gauges.items():
                            cf.gauges[family] = gauge
                            cf.calibration[family] = calibration
                    if rcache is not None:
                        rcache[fit_key] = _dc.replace(
                            cf,
                            gauges=dict(cf.gauges),
                            needles=dict(cf.needles),
                            calibration=dict(cf.calibration),
                            unturned=list(cf.unturned),
                        )
                if car.scene is not None and cf.digital_plan is None:
                    panel = getattr(car.scene, "digital_panel", None)
                    if panel is not None:
                        panel.bind_gauges(cf)
            except ValueError as error:
                if rcache is not None and fit_key not in rcache:
                    rcache[fit_key] = error
                log(f"cockpit: {error}; the interior stays the host's")
            else:
                if cf.source != "cockpit":
                    log(f"cockpit: {cf.source}")
                if not cf.lod0_atlases and opts.same_vehicle_host:
                    # Forza ships a placeholder cockpit; the host's vanilla interior is
                    # this vehicle's (same model or badge twin) and complete.
                    log(
                        f"cockpit: placeholder Forza cockpit and the host is the same vehicle "
                        f"({opts.same_vehicle_host}): the interior stays the host's"
                    )
                    report["cockpit_host"] = {"forza": cf.source, "same_vehicle": opts.same_vehicle_host}
                    cf = None
                    # The chase views draw the main carbin's wheel and the host's vanilla
                    # rig turns it and holds it: it goes onto the host interior's own wheel,
                    # skinned to the host's steering record (issue #86).
                    from dsfforza.convert.damage import load_mesh

                    try:
                        wheel_host = cockpit.host_cockpit(payload(stream, child(child(full, "NONR"), "UPVH")))
                    except ValueError as error:
                        log(f"main-carbin steering wheel: {error}; kept where Forza has it")
                    else:
                        target = cockpit.host_wheel(load_mesh(stream, interior), wheel_host.wheel_skin, place.forza)
                        if target is None:
                            log("main-carbin steering wheel: the host's interior has no wheel; kept where Forza has it")
                        elif align_steering_wheel(target, "host interior's"):
                            skin = {"steering_wheel": wheel_host.wheel_skin}
                else:
                    host_cp = cockpit.host_cockpit(payload(stream, child(child(full, "NONR"), "UPVH")))
                    skin = {"steering_wheel": host_cp.wheel_skin}
                    # The hands grip the cockpit's wheel in every view; the chase views draw
                    # the main carbin's, which Forza models elsewhere (up to 17 cm away): it
                    # goes onto the cockpit wheel, at its size (dsfcars.asi [hands] moves the
                    # chase views' driver onto that rim too).
                    align_steering_wheel(cf.wheel, "cockpit's")

    # With legacy damage only the full entry's shadow LOD uses the host links.
    links = _read_host_glass_links(stream, full, opts)
    if links is not None:
        key = "shadow_glass_links" if opts.damage else "glass_links"
        log(f"{key.replace('_', ' ')}: { ({k: tuple(v) for k, v in links.items()}) }")
        report[key] = {k: list(v) for k, v in links.items()}

    exp_lods = frozenset(set(opts.lods.values()) | {opts.shadow_lod, opts.exterior_lod})
    pe_base_key = (
        opts.plates,
        opts.damage,
        bool(cf),
        bool(skin),
        bool(opts.textures),
        bool(opts.host_free_hierarchy),
        swap_up_set,
    )
    pe_hit = None
    if rcache is not None:
        for prev_lods, val in rcache.get(("_pe_sets", pe_base_key), ()):
            if exp_lods <= prev_lods:
                pe_hit = val
                break
    hf_plates: list = []
    if pe_hit is not None:
        import dataclasses

        cached_body, cached_hf_plates, plate_rep, exposed_rep = pe_hit
        car = dataclasses.replace(car, body=cached_body)
        hf_plates = list(cached_hf_plates)
        if plate_rep is not None:
            report["plates"] = plate_rep
        if exposed_rep is not None:
            report["exposed"] = exposed_rep
    else:
        plate_rep = exposed_rep = None
        up_tail = [s for s in car.body if s.name in swap_up_set] if swap_up_set else []
        stowed_now = [s for s in car.body if s.name not in swap_up_set] if swap_up_set else car.body
        if opts.plates and stowed_now:
            import dataclasses

            from dsfforza.convert import plates

            stowed_car = dataclasses.replace(car, body=stowed_now) if up_tail else car
            planning_body = decals.plate_body(stowed_now, car.folder, lods) if opts.textures else None
            if opts.host_free_hierarchy:
                # Host-free plates: standard DSF San Francisco sizes/priors (zero reads of
                # template 266's plate submodels), synthesized directly via synthesize_plate_mesh().
                plate_lods = sorted({sub.lod for s in stowed_car.body for sub in s.subsections if sub.lod > 0})
                locators = getattr(getattr(stowed_car, "scene", None), "plate_locators", ())
                plate_plan = plates.plan(
                    stowed_car.body if planning_body is None else planning_body,
                    place,
                    hw.hub_y - front_radius,
                    None,
                    plate_lods,
                    log=log,
                    plate_locators=locators,
                )
                hf_plates = list(plate_plan.plates)
                if hf_plates:
                    stowed_now = plates.without_forza_plates(stowed_now)
                for p in hf_plates:
                    log(
                        f"plates: {p.end} {p.source} on {p.surface}, {p.size[0]:.3f} x {p.size[1]:.3f} m at "
                        f"s {p.centre[0]:+.3f} y {p.centre[1]:+.3f}, tilt {p.tilt:+.2f}"
                        + (f", bend {p.bend:.2f}" if p.bend else "")
                        + (f" ({p.note})" if p.note else "")
                    )
            else:
                # Read the host's plates before its geometry is replaced; the plates
                # join the body as synthetic sections, so damage, LODs and the shadow
                # treat them like Forza geometry.
                host = plates.host_plates(stream, full)
                stowed_now, plate_plan = plates.apply(
                    stowed_car, place, hw.hub_y - front_radius, host, log=log, planning_body=planning_body
                )
            car = dataclasses.replace(car, body=[*stowed_now, *up_tail])
            plate_rep = plate_plan.report
            report["plates"] = plate_rep

        if opts.damage and stowed_now:
            # Bonnet/boot undersides and the trims under the bonnet into their own
            # subsections (before the lamp plan, which keys on subsections), so
            # DamagePlan can texture what a missing bonnet exposes like vanilla.
            import dataclasses

            from dsfforza.convert import damage, trims

            engine = damage.engine_placement(car.name, opts.gamedbs, car.folder)
            native = trims.settings(car.folder).keys() if opts.textures else set()
            stowed_now, exposed = damage.split_exposed(
                stowed_now,
                place,
                log=log,
                engine=engine,
                lods=set(exp_lods),
                native_bay=trims.RGB & native,
                native_floor=(trims.RGB | trims.CONSTANT.keys()) & native,
                shared_trim_ids=decals.shared_trim_ids(stowed_now, exp_lods, native) if native else frozenset(),
            )
            car = dataclasses.replace(car, body=[*stowed_now, *up_tail])
            exposed_rep = exposed
            report["exposed"] = exposed_rep
            from dsfforza.convert import trim_art as _trim_art

            _trim_art._OCCLUDER_CACHE.clear()
        if rcache is not None:
            rcache.setdefault(("_pe_sets", pe_base_key), []).append(
                (exp_lods, (car.body, tuple(hf_plates), plate_rep, exposed_rep))
            )

    paint_colours: list = []
    active_bases: list[str] = []
    shared_nodamage_uids: list[bytes] = []
    if opts.paint:
        from dsfforza.convert import paint

        if car.scene is not None:
            paint_colours = car.scene.colours
        else:
            gamedb = next((Path(g) for g in opts.gamedbs if g and Path(g).exists()), None) or paint.find_gamedb(
                car.folder
            )
            paint_colours = paint.forza_colours(gamedb, car.name, car.folder) if gamedb else []
            active_bases = paint.active_base_textures(paint.pick_colours(paint_colours))

    if opts.textures:
        # Plates and damage can replace subsections. Resolve the final UVs and triangle IDs.
        base_main_paths = fm.resolve_base_paths(car.folder, active_bases, lod0=False) if active_bases else None
        artwork = decals.plan(
            car.folder,
            car.body,
            lods,
            wheels,
            factory_livery=car.factory_livery,
            base_paths=base_main_paths,
        )
        if scene is not None:
            from dsfforza.convert import fh4_emblems, fh4_ext_badges

            # Include the new CH2 routes without counting duplicate rims in the shared atlas.
            fh4_emblems.plan(
                artwork,
                [*wheels[0], *(wheel[0] for wheel in sides.values())],
                wheels[1],
                fits=_emblem_wheel_fits(
                    car.wheel, rear_wheel, sides, fits["front"], dims.tyre_centre, rear_fit, rear_centre
                ),
            )
        if brakes:
            calipers.plan(artwork, car.folder, brakes)
        if scene is not None:
            fh4_ext_badges.bind(artwork, car.body, lods, fm.scene_sheets(car.folder))
        report["decals"] = artwork.report()
        installed_decal_uids = decals.install(
            stream,
            full,
            exterior,
            (tex_full, tex_ext),
            artwork,
            seed,
            trim_lods=(set(opts.lods.values()) | {opts.shadow_lod}, {opts.exterior_lod}),
        )
        report["decals"]["uids"] = installed_decal_uids
        if fm.NODAMAGE in artwork.multi_textures:
            shared_nodamage_uids = [bytes.fromhex(installed_decal_uids[k]) for k in artwork.multi_textures[fm.NODAMAGE]]
        layout.update(tex_full.layout)
        layout.update(tex_ext.layout)

    full_body = draw_body(car.body, traffic=True)
    stock_body = draw_body(car.body, traffic=False) if full_body is not car.body else car.body
    dmg = None
    if opts.damage:
        from dsfforza.convert import damage

        dmg = damage.DamagePlan(
            stream,
            full,
            exterior,
            car if full_body is car.body else replace(car, body=full_body),
            place,
            opts.damage_opts,
            log=log,
            interior=interior,
            engine=damage.engine_placement(car.name, opts.gamedbs, car.folder),
            host_cache=rcache,
            exclude_box_sections=swap_up_set,
            host_free_layout=hf_gen.layout if hf_gen is not None else None,
        )
        if not opts.skip_full:
            groups = opts.active_aero(car.body, place, dmg.upvh) if opts.active_aero is not None else ()
            if popup_hinge_groups and not any(g.owner_role == 37 for g in groups):
                groups = tuple(groups) + popup_hinge_groups
            elif swap_up_names:
                from dsfforza.convert import active_aero

                groups = tuple(groups) + active_aero.popup_swap_groups(swap_down_names, swap_up_names, dmg.upvh)
            if groups and dmg.bind_panels(groups, seed=seed):
                _remap_panel_bindings(dmg.independent.moved, brakes, host_cp, skin, report)
                skin = dmg.panel_skin(skin)
            elif swap_up_set:
                # Fallback if panel allocation failed: never draw raised and stowed overlapping.
                car = replace(car, body=[s for s in car.body if s.name not in swap_up_set])
                full_body = [s for s in full_body if s.name not in swap_up_set]
                stock_body = [s for s in stock_body if s.name not in swap_up_set]
                dmg.car = replace(dmg.car, body=full_body)
                swap_down_names = swap_up_names = ()
                swap_down_set = swap_up_set = frozenset()
        if not opts.skip_full:
            moved_mirrors = dmg.plan_mirrors()
            if moved_mirrors is not None:
                _remap_panel_bindings(moved_mirrors, brakes, host_cp, skin, report)
        report["damage"] = dmg.report

    from dsfforza.convert import generated_lights

    chase_body = None
    partial_panels = {}
    if opts.chase_cabin and cf is not None and cf.lod0_atlases:
        from dsfforza.convert.cockpit.chase import cabin_sections, exterior_sections

        outside = exterior_sections(
            stock_body,
            opts.exterior_lod,
            partial=partial_panels,
            decals=tex_ext.decals if tex_ext else (),
            cabin=cabin_sections(cf.static),
            hidden=swap_up_set,
        )
        chase_body = (outside, opts.exterior_lod)

    lamps = light_entries = None
    if opts.lights:
        from dsfforza.convert import lights

        texel = None
        if tex_full is not None:
            from dsfforza.convert import forza_materials as fm

            texel = lights.texel_sampler(fm.AtlasCache(car.folder, read_only=True))
        fh1 = car.game == "FH1"  # the carbin's section version; FH1's lamp states say which tail lamps brake only
        native_lenses = tex_full.texturing.native_lens_subs if tex_full is not None else frozenset()
        popup_transforms = {}
        popup_stowed: frozenset[str] = frozenset()
        popup_raised: frozenset[str] = frozenset()
        if dmg is not None and dmg.independent is not None:
            from dsfforza.convert import active_aero

            popup_transforms = active_aero.popup_open_transforms(dmg.independent)
            popup_stowed, popup_raised = active_aero.popup_swap_sets(dmg.independent)
        lamps = lights.LampPlan.build(
            car.body,
            place,
            axle_mid,
            texel,
            fh1=fh1,
            native_lenses=native_lenses,
            popup_transforms=popup_transforms,
            popup_stowed=popup_stowed,
            popup_raised=popup_raised,
        )
        data = payload(stream, child(child(full, "NONR"), "UPVH"))
        light_entries, reason = generated_lights.assign(lamps, data, None if opts.skip_full else dmg, chase_body)
        report["light_generation"] = {"generated": light_entries is not None, "reason": reason}
        if tex_full is not None:
            t_opt = tex_full.texturing
            passive_subs = {
                sid
                for sid in (set(t_opt.optics_backing_subs) | set(t_opt.optics_glass_subs))
                if not lamps.emit_light_map_by_id(sid)
            }
            active_optics = set(t_opt.optics_mul_map) | set(t_opt.optics_cov_map) | passive_subs
            if active_optics:
                lamps.bind_native_optics(car.body, place, axle_mid, active_optics)
        report["lights"] = lamps.report()
        # A retry can change damage ownership or LOD. Cache only encoded
        # materials, and only for the same emitter IDs and slot owners.
        lamp_key = (
            (
                "lamps_done",
                tuple(id(s) for s in car.body),
                id(tex_full.texturing),
                tuple((l.key, l.light_id, l.flags) for l in lamps.lamps.values()),
                tuple((lid, l.key if l else None) for _, lid, l in lamps.slots),
            )
            if rcache is not None and tex_full is not None
            else None
        )
        lamp_hit = rcache.get(lamp_key) if lamp_key is not None else None
        if lamp_hit is not None:
            cached_dds, cached_native_lamps = lamp_hit
            if tex_full is not None and cached_dds is not None:
                tex_full.install_dds_bytes(stream, full, cached_dds)
            if tex_full is not None and cached_native_lamps is not None:
                tex_full.install_native_lamps_data(stream, full, exterior, tex_ext, cached_native_lamps)
                layout.update(tex_full.layout)
                if tex_ext is not None:
                    layout.update(tex_ext.layout)
        else:
            native_lamps = None
            if tex_full is not None:
                tex_full.finalize_dds(stream, full, log=log)
                native_lamps = tex_full.install_native_lamps(
                    stream, full, exterior, tex_ext, car.body, lamps, place=place
                )
                if native_lamps is not None:
                    layout.update(tex_full.layout)
                    if tex_ext is not None:
                        layout.update(tex_ext.layout)
                    parts_log = []
                    if native_lamps.backing_specs:
                        parts_log.append(f"{len(native_lamps.backing_specs)} backing")
                    if native_lamps.glass_specs:
                        parts_log.append(f"{len(native_lamps.glass_specs)} glass")
                    if native_lamps.cover_emits:
                        cov_desc = ", ".join(
                            f"{end}({len(ce.dds):#x}B)" for end, ce in sorted(native_lamps.cover_emits.items())
                        )
                        parts_log.append(f"covers: {cov_desc}")
                    if parts_log:
                        log("lights: native v4 lamp shaders installed: " + "; ".join(parts_log))
            if lamp_key is not None:
                rcache[lamp_key] = (getattr(tex_full, "_last_dds", None), native_lamps)
        log(f"lights: {len(lamps.lamps)} lamps on {len(lamps.slots)} light entries, {len(lamps.unlit)} unlit")

    if stock_body is not car.body:
        car = replace(car, body=stock_body)

    def _bake_skies(body_secs, target_lods):
        if not swap_up_set:
            return body_skies(body_secs, target_lods)
        # Bake stowed geometry occluded only by stowed geometry (zero AO change
        # when closed) and raised pods occluded by stationary + raised geometry.
        stowed = [s for s in body_secs if s.name not in swap_up_set]
        raised = [s for s in body_secs if s.name in swap_up_set]
        raised_occ = [s for s in body_secs if s.name not in swap_down_set]
        return {
            **body_skies(stowed, target_lods, occluders=stowed),
            **body_skies(raised, target_lods, occluders=raised_occ),
        }

    sky_body = _bake_skies(car.body, (*opts.lods.values(), opts.shadow_lod, opts.exterior_lod))
    full_sky = sky_body if full_body is car.body else _bake_skies(full_body, tuple(opts.lods.values()))

    def _synth_rigid_plates(target_builder: Builder, target_lod: int, *, exterior_flag: bool) -> list[NewSub]:
        if not hf_plates:
            return []
        from dsfforza.convert import plates as _plates

        added: list[NewSub] = []
        for plate in hf_plates:
            pm = _plates.synthesize_plate_mesh(
                plate,
                lod=target_lod,
                exterior=exterior_flag,
                s9=(0, 0, 0, 1),
                uv1=_plates.PLATE_CLEAN_UV1,
            )
            idx_list = list(struct.unpack(f"<{len(pm.indices) // 2}H", pm.indices))
            added.append(target_builder.add_flat(pm.material, pm.vertices, idx_list))
        return added

    def add_links(builder, lods, mask, template, *, exterior):
        # Xbox host-free builds have empty suspension parents. PC scenes can
        # provide their own running gear and have a different wheel hierarchy.
        if hf_gen is None or dmg is None or car.scene is not None:
            return
        # Some Xbox cars have the entire floor and wheel wells in "body".
        # Check the actual surfaces in both models (research/wheels.md, #1324).
        from dsfforza.convert.forza2dsf import suspension

        centres = (
            (half_track, hw.hub_y, axle_mid + dims.wheelbase / 2),
            (rear_half_track, rear_hub_y, axle_mid - dims.wheelbase / 2),
        )
        links = suspension.add_parts(builder, lods, mask, dmg.upvh, template, centres, exterior=exterior)
        report.setdefault("suspension", {})["exterior" if exterior else "full"] = links

    variant_delta = 0
    full_vista = None
    if not opts.skip_full:
        # Full entry: part 0 gets the body per LOD, the wheel part gets the wheel.
        builder = Builder(seed, layout=layout)
        part_lods: dict[int, dict[int, list[NewSub]]] = {0: {}}
        for mask, lod in opts.lods.items():
            if dmg is not None:  # per-panel parts plus the merged part 0
                vista = None
                if car.scene is not None:
                    from dsfforza.convert import fh4_forzavista

                    vista = fh4_forzavista.replacement(dmg, mask, tex_full)
                panel_options = {
                    "textures": tex_full,
                    "merge": opts.merge_submodels,
                    "skin": skin,
                    "lamps": lamps,
                    "sky_map": full_sky,
                    "host_free_plates": hf_plates,
                }
                original_count = vista.original_draw_count(dmg, builder, lod, panel_options) if vista else None
                dmg.full_lod(builder, part_lods, mask, lod, vista=vista, **panel_options)
                if vista:
                    full_vista = vista
                if original_count is not None:
                    # Compare both merges before the calipers append their own body draws.
                    variant_delta = fh4_forzavista.merged_count(part_lods, tex_full) - original_count
            else:
                part_lods[0][mask] = add_geometry(
                    builder,
                    full_body,
                    lod,
                    place,
                    wheel=False,
                    textures=tex_full,
                    merge=opts.merge_submodels,
                    skin=skin,
                    glass_links=links,
                    lamps=lamps,
                    sky_map=full_sky,
                ) + _synth_rigid_plates(builder, lod, exterior_flag=False)
            for wheel_part in hw.full_parts:  # Desanne: part 31; 33 hosts split front/rear
                part_lods.setdefault(wheel_part, {})[mask] = add_geometry(
                    builder,
                    wheel_sections(0, wheel_part, lod, finest=mask == min(opts.lods)),
                    lod,
                    place,
                    wheel=True,
                    wheel_fit=part_fit(0, wheel_part),
                    wheel_arches=_part_arch(arches, hw.axles, right_parts, 0, wheel_part),
                    wheel_source_sections=lambda at, wp=wheel_part: wheel_sections(
                        0, wp, at, finest=True, record=False
                    ),
                    textures=tex_full,
                )
        shadow_sections = [s for s in car.body if s.name not in swap_up_set] if swap_up_set else car.body
        part_lods[0][SHADOW_MASK] = add_geometry(
            builder,
            shadow_sections,
            opts.shadow_lod,
            place,
            wheel=False,
            textures=tex_full,
            merge=opts.merge_submodels,
            skin=skin,
            glass_links=links,
            lamps=lamps,
            sky_map=sky_body,
        ) + _synth_rigid_plates(builder, opts.shadow_lod, exterior_flag=False)
        nonr = child(full, "NONR")
        modl = child(nonr, "MODL")
        host_modl = payload(stream, modl)
        add_links(builder, part_lods, min(opts.lods), host_modl, exterior=False)
        if brakes:
            # One upright bake for both entries, using the sharpest fitted wheel.
            lod = min(opts.lods[min(opts.lods)], opts.exterior_lod)
            baked_axles: set[str] = set()
            for part in hw.full_parts:
                if (0, part) in right_parts:
                    continue
                axle = hw.axles.get((0, part), "both")
                if axle in baked_axles:
                    continue
                baked_axles.add(axle)
                sections = wheel_sections(0, part, lod, record=False)
                calipers.bake(brakes, axle, arches[axle], sections, lod, part_fit(0, part))
            calipers.add_parts(builder, part_lods, min(opts.lods), tex_full, brakes, exterior=False)
        if car.scene is not None:
            builder.split_scene_draws(part_lods)
        full_twins = rebuild_drsp(
            stream,
            child(child(full, "MDXN"), "DRSP"),
            builder,
            keep_host_materials=opts.keep_host_materials or bool(opts.textures),
            mul_to_refl=tex_full.mul_to_refl if tex_full is not None else None,
        )
        modl.payload = rebuild_modl(
            host_modl,
            part_lods,
            sub_twins=full_twins,
            # A decoded scene can have glass plus lamp backings and no lens twins.
            # DSF uses the low four submodel index bits as its transparent sort key.
            transparent_first=car.scene is not None,
            optics_order=tex_full.optics_order if tex_full is not None else None,
        )
        upvh = child(nonr, "UPVH")
        middle = None
        if dims.middle_axle:
            outer, model_z = dims.middle_axle
            middle = ((outer - (dims.anchor_rear_width or rear_width)) / 2, place.dz - model_z)
        upvh.payload, hubs = patch_hubs(
            payload(stream, upvh),
            axle_mid + dims.wheelbase / 2,
            axle_mid - dims.wheelbase / 2,
            half_track,
            hw.hub_y,
            rear_half_track,
            rear_hub_y,
            middle=middle,
        )
        rear_size = (rear_radius, rear_width)
        upvh.payload, sized = fit_wheel_collision(upvh.payload, (front_radius, front_width), rear_size)
        log(
            f"wheel collision cylinders: {sized} sized to the tyres (front r {front_radius:.3f} "
            f"w {front_width:.3f}, rear r {rear_size[0]:.3f} w {rear_size[1]:.3f})"
        )
        if lamps is not None and light_entries is None:
            upvh = child(nonr, "UPVH")
            upvh.payload = lamps.patch_upvh(payload(stream, upvh))
        if dmg is not None:
            upvh = child(nonr, "UPVH")
            upvh.payload, _ = dmg.patch_upvh(payload(stream, upvh))
            if hf_gen is not None:
                from dsfforza.convert.damage import hierarchy_gen

                upvh.payload = hierarchy_gen.finalize_host_free_upvh(upvh.payload, dmg, hf_gen)
        vertex_bytes = sum(len(b) for b in builder.buffers.values())
        log(
            f"full entry: {len(builder.subs)} submodels, {vertex_bytes // 1024} KiB vertices, "
            f"{len(builder.indices)} indices; {hubs} hub positions patched"
        )
        report["full"] = {
            "submodels": len(builder.subs),
            "vertex_bytes": vertex_bytes,
            "indices": len(builder.indices),
            "hubs_patched": hubs,
        }
        del builder, part_lods
        # tex_full is only used for full_lod / lights; keep its tiny wheel_blur_tint tuple and
        # drop DDS/render scratch caches on the shared Texturing before exterior & cockpit run.
        wheel_blur_tint = tex_full.texturing.wheel_blur_tint if tex_full is not None else None
        if tex_full is not None:
            tex_full.release_encode_caches()
        tex_full = None
        if opts.textures:
            from dsfforza.convert import forza_materials as fm

            for k in [k for k in fm._DECODED if k[0].lower().endswith(("lights.xds", "wheel.xds", "wheel_blur.xds"))]:
                fm._DECODED.pop(k, None)

    def build_exterior(chase=None, cabin_sections=None, body_cache=None) -> None:
        """The clean exterior entry. chase: a filled cockpit.ChaseCabin; with
        `cabin_sections` (one of its cullings) the cockpit's cabin, on the interior entry's
        materials, replaces the main carbin's LOD-1 cabin."""
        from dsfforza.convert.cockpit.chase import body_triangles

        body_sections = chase_body[0] if cabin_sections else car.body

        partial = partial_panels if cabin_sections else None
        # Clean exterior entry: body in part 0, the wheel in the part(s) the wheel records'
        # LOD links name (the last part on the Desanne).
        ext_modl_entry = child(child(exterior, "NONR"), "MODL")
        ext_template = payload(stream, ext_modl_entry)
        ext_parts = struct.unpack_from("<I", ext_template)[0]
        if cabin_sections and body_cache is not None and "snap" in body_cache:
            # Reuse the exterior body built on the previous cabin attempt (only cabin_sections changed).
            snap_counter, snap_bufs, snap_idx, snap_subs, snap_body = body_cache["snap"]
            ext_builder = Builder(
                seed[:3] + bytes([seed[3] ^ 0xFF]),
                counter=snap_counter,
                buffers={k: bytearray(v) for k, v in snap_bufs.items()},
                indices=list(snap_idx),
                subs=list(snap_subs),
                layout=dict(layout),
            )
            ext_body = list(snap_body)
        else:
            ext_builder = Builder(seed[:3] + bytes([seed[3] ^ 0xFF]), layout=dict(layout))
            if dmg is not None:
                ext_body = dmg.exterior(
                    ext_builder,
                    opts.exterior_lod,
                    vista=fh4_forzavista.replacement(dmg, EXTERIOR_MASK, tex_ext, full=full_vista)
                    if full_vista
                    else None,
                    sections=body_sections,
                    partial_tris=partial,
                    textures=tex_ext,
                    merge=opts.merge_submodels,
                    skin=skin,
                    lamps=lamps,
                    shared=SHARED_EXTERIOR,
                    sky_map=sky_body,
                    host_free_plates=hf_plates,
                )
            else:
                ext_body = add_geometry(
                    ext_builder,
                    body_sections,
                    opts.exterior_lod,
                    place,
                    wheel=False,
                    sub_tris=body_triangles(body_sections, opts.exterior_lod, partial),
                    textures=tex_ext,
                    merge=opts.merge_submodels,
                    skin=skin,
                    glass_links=links,
                    lamps=lamps,
                    shared=SHARED_EXTERIOR,
                    sky_map=sky_body,
                ) + _synth_rigid_plates(ext_builder, opts.exterior_lod, exterior_flag=True)
            if cabin_sections and body_cache is not None:
                body_cache["snap"] = (
                    ext_builder.counter,
                    {k: bytes(v) for k, v in ext_builder.buffers.items()},
                    list(ext_builder.indices),
                    list(ext_builder.subs),
                    list(ext_body),
                )
        if cabin_sections:
            ext_builder.layout.update(chase.layout)
            sky_cabin = getattr(chase, "sky_map", None) if cabin_sections is chase.sections else None
            if sky_cabin is None:
                cabin_occ = getattr(chase, "sky_occluders", None) or (*body_sections, *cabin_sections)
                sky_cabin = body_skies(cabin_sections, 0, occluders=cabin_occ)
            cabin = add_geometry(
                ext_builder,
                cabin_sections,
                0,
                place,
                wheel=False,
                textures=chase.binding,
                merge=True,
                shared=chase.shared,
                skin={"steering_wheel": host_cp.wheel_skin},
                sky_map=sky_cabin,
            )
            ext_body = ext_body + cabin
        ext_lods = {0: {EXTERIOR_MASK: ext_body}}
        for wheel_part in hw.exterior_parts or [ext_parts - 1]:
            ext_lods[wheel_part] = {
                EXTERIOR_MASK: add_geometry(
                    ext_builder,
                    wheel_sections(2, wheel_part, opts.exterior_lod),
                    opts.exterior_lod,
                    place,
                    wheel=True,
                    wheel_fit=part_fit(2, wheel_part),
                    wheel_arches=_part_arch(arches, hw.axles, right_parts, 2, wheel_part),
                    wheel_source_sections=lambda at, wp=wheel_part: wheel_sections(
                        2, wp, at, finest=True, record=False
                    ),
                    shared=SHARED_EXTERIOR,
                    textures=tex_ext,
                )
            }
        add_links(ext_builder, ext_lods, EXTERIOR_MASK, ext_template, exterior=True)
        if brakes:
            calipers.add_parts(ext_builder, ext_lods, EXTERIOR_MASK, tex_ext, brakes, exterior=True)
        if car.scene is not None:
            ext_builder.split_scene_draws(ext_lods)
        ext_twins = rebuild_drsp(
            stream,
            child(child(exterior, "MDXN"), "DRSP"),
            ext_builder,
            keep_host_materials=bool(opts.textures),
            mul_to_refl=tex_ext.mul_to_refl if tex_ext is not None else None,
        )
        ext_modl_entry.payload = rebuild_modl(
            ext_template,
            ext_lods,
            sub_twins=ext_twins,
            # A decoded scene can have glass plus lamp backings and no lens twins.
            # DSF uses the low four submodel index bits as its transparent sort key.
            transparent_first=car.scene is not None,
            optics_order=tex_ext.optics_order if tex_ext is not None else None,
        )
        log(f"exterior entry: {len(ext_builder.subs)} submodels")
        report["exterior"] = {"submodels": len(ext_builder.subs)}
        if ext_builder.dial_trace:
            report["exterior"]["_dial"] = ext_builder.dial_trace

    def build_exterior_with_cabin(chase) -> None:
        """build_exterior with the cockpit's whole cabin; where that puts the entry over
        `opts.exterior_check`, the cabin gives way before the body's LOD does: culled to the
        chase ring, then to the ring's rear half (the eyes the chase camera looks from), then
        the LOD-1 cabin (cockpit.chase)."""
        from dsfforza.formats.chnk import entry_size

        drsp = child(child(exterior, "MDXN"), "DRSP")
        original = list(drsp.children)
        # Cabin retries restore the original DRSP. A body with Forzavista
        # must reinstall its exterior MACOs along with its geometry.
        body_cache = None if full_vista else {}
        tries = [
            ("whole cockpit cabin", lambda: chase.sections),
            ("chase ring", lambda: chase.ensure_culled(rear=False)),
            ("rear half of the chase ring", lambda: chase.ensure_culled(rear=True)),
            ("LOD 1", lambda: None),
        ]
        rejected = []
        for name, get_sections in tries:
            sections = get_sections()
            drsp.children = list(original)
            chase.binding.atlas_triangles = chase.binding.flat_triangles = 0
            build_exterior(chase, sections, body_cache=body_cache if sections is not None else None)
            size = entry_size(child(exterior, "MDXN"))
            problems = [] if sections is None or opts.exterior_check is None else opts.exterior_check(exterior)
            flat = {
                "atlas_triangles": chase.binding.atlas_triangles,
                "flat_triangles": chase.binding.flat_triangles,
            }
            if not sections:
                flat = {}
            if not problems:
                if sections is None and report.get("brake_rotors_simplifiable"):
                    report["brake_rotors_crowded_cabin"] = True
                elif rejected:
                    recovered = opts.recover_cabin(stream, full, seed, exterior, rejected, opts.exterior_check)
                    if recovered is not None:
                        name, flat, recovered_reports = recovered
                        report.update(recovered_reports)
                        size = entry_size(child(exterior, "MDXN"))
                        log(f"exterior entry: packed {name} to fit")
                report["chase_cabin"] = {**chase.report, "cabin": name, "mdxn": size, **flat}
                log(
                    f"exterior entry: the cabin from {name}, MDXN {size:#x}"
                    + (
                        f"; textured triangles {flat['atlas_triangles']} from the atlas, {flat['flat_triangles']} flat"
                        if flat
                        else ""
                    )
                )
                return
            if opts.recover_cabin is not None:
                rejected.append((_copy.deepcopy(exterior), (name, flat, _cabin_reports(report))))
            log(f"exterior entry: the cabin from {name}: MDXN {size:#x}, over: {'; '.join(problems)}")

    chase = None
    exterior_first = not (opts.chase_cabin and cf is not None and cf.lod0_atlases and not opts.full_only)

    if cf is not None:
        from dsfforza.convert import cockpit

        nonr = child(full, "NONR")
        upvh = child(nonr, "UPVH")
        host_upvh = payload(stream, upvh)
        # The engine turns a needle only through a gauge record for its id: give a
        # one-gauge host (speedometer only, or the MP4-12C's tachometer only) the other.
        need = {cockpit.GAUGE_IDS[f] for f in cf.gauges if f in cockpit.GAUGE_IDS}
        host_upvh, gauges_added = cockpit.add_gauge_records(host_upvh, need)
        if gauges_added:
            host_cp = cockpit.host_cockpit(host_upvh)
            log(f"cockpit: gauge records added for ids {gauges_added} (the host has no entry for them)")
        unturned = cockpit.drop_unturned(cf, host_cp.gauge_slots)
        if unturned:
            log(f"cockpit: no {', '.join(unturned)} needle: the host has no gauge record to turn it")
        upvh.payload, hier = cockpit.patch_hierarchy(host_upvh, host_cp, place, cf)
        _bind_cockpit_popup_sections(cf, dmg)
        if gauges_added:
            hier["gauges_added"] = gauges_added
        eye = place.point(cf.eye)
        # The driver model sits on the seat marker (role 10) and its hands orbit the
        # vanilla steering-marker point in the seat's frame (VANILLA_MARKER_FROM_SEAT):
        # placing the seat from the steering marker keeps that turn centre on the wheel's
        # column; on the few low-roof cars where Tanner's posed head upper hull for the
        # host's VSCT byte +3 rig intersects Forza's outer roof, roof_drop lowers the
        # seat vertically by that exact depth.
        cabin = {n.lower() for n in cockpit.geometry.MAIN_CABIN}
        roof_tris = vehicle_cameras.section_triangles(
            [s for s in car.body if s.name.lower() not in cabin and s.name not in swap_up_set], place, opts.exterior_lod
        )
        upvh.payload, hier["seats"] = cockpit.patch_seats(upvh.payload, eye, roof_tris, rig=opts.occupant_rig)
        # FUN_0088DF80 case 0x14 places eye relative to the role-0x2F steering marker
        # (steering.pivot, which includes hand_shift along the column).
        camera = cockpit.camera_params(eye, hier["steering"]["pivot"][0])
        cf.camera = None
        vo3d = child(nonr, "VO3D")
        # The speedometer stops at the Forza dial's last mark (p605). For FH4 cars
        # whose digital speedometer binds later in convert_interior(), surface its
        # live speed capability before patching VO3D so digital-only speedos get p605=255.
        panel = getattr(car.scene, "digital_panel", None)
        panel_provides = panel.provides(cf.static) if panel is not None and cf.digital_plan is None else ()
        gauge_vo3d = cockpit.gauge_params(cf, provides=panel_provides)
        # The hand rig's offset from the steering marker would move the wheel off its Forza place;
        # dsfcars.asi [hands] puts the hands on the rim the steering report describes.
        vo3d.payload = cockpit.patch_vo3d(
            payload(stream, vo3d), {**camera, **gauge_vo3d, **cockpit.hand_params(hier["steering"])}
        )

    if not opts.skip_full:
        # The Bonnet camera: in front of the Forza windscreen, where vanilla cars have it
        # relative to theirs (the host's sat inside lower cars' cabins).
        vo3d = child(child(full, "NONR"), "VO3D")
        host_cam = vehicle_cameras.bonnet_camera(payload(stream, vo3d), camera_ground)
        windscreen = vehicle_cameras.windscreen_centre(vehicle_cameras.forza_windscreen(car.body, place))
        cam_report = {"ground": round(camera_ground, 4), "host": [round(c, 4) for c in host_cam]}
        if windscreen is None:
            cam_report["kept"] = f"no {vehicle_cameras.WINDSCREEN_SECTION} section"
            log(f"bonnet camera: no {vehicle_cameras.WINDSCREEN_SECTION}; the host's stays")
        else:
            cam_body = [s for s in car.body if s.name not in swap_up_set] if swap_up_set else car.body
            body = vehicle_cameras.section_triangles(cam_body, place, opts.exterior_lod)
            cam, rays = vehicle_cameras.bonnet_position(windscreen, body)
            cam_report.update({"windscreen": [round(c, 4) for c in windscreen], "rays": rays})
            if rays["above"] is not None or rays["ahead"] is not None:
                # Inside the cabin or a blocked view (bonnet_position): vanilla cameras never
                # are, nor are any of the 482 disc glassF ports (1/614 across disc+DLC: AUD_3_R18TDI_11
                # hits body 0.291 m ahead). The FG Falcon #19's lexanF is all its glazing in one
                # section, so its "windscreen centre" fell under the roof glass (#439).
                cam_report["kept"] = "blocked: " + ", ".join(k for k in ("above", "ahead") if rays[k] is not None)
                log(f"bonnet camera: {tuple(round(c, 3) for c in cam)} is blocked ({rays}); the host's stays")
            else:
                params = vehicle_cameras.bonnet_params(cam, camera_ground)
                vo3d.payload = vehicle_cameras.patch_vo3d(payload(stream, vo3d), params)
                cam_report.update(
                    {
                        "camera": [round(c, 4) for c in cam],
                        "vo3d": {str(k): round(v, 4) for k, v in params.items()},
                    }
                )
                log(f"bonnet camera: {tuple(round(c, 3) for c in cam)} (host's {tuple(round(c, 3) for c in host_cam)})")
        report["bonnet_camera"] = cam_report
    if opts.exhaust and not opts.skip_full:
        # Smoke, backfire and the exhaust sound come out of the Forza tailpipes, not the
        # host's (src/dsfforza/convert/exhaust.py). It can add or
        # drop marker records, which moves the record and marker indices after them.
        from dsfforza.convert import exhaust

        upvh = child(child(full, "NONR"), "UPVH")
        tips = exhaust.find_tips(car.body, place, locators=getattr(scene, "exhaust_locators", None))
        # Without tips: the host body's box onto the Forza body's, as for the damage panels.
        boxes = (dmg.full_field.box, dmg.forza_box) if dmg is not None else None
        upvh.payload, report["exhaust"] = exhaust.patch_upvh(
            payload(stream, upvh),
            tips,
            boxes,
            body=car.body,
            place=place,
            damage=dmg,
            lods=(*opts.lods.values(), opts.exterior_lod),
        )
        log(exhaust.describe(report["exhaust"]))
    if not opts.skip_full:
        # Mirror, gauge and marker edits can move records. Resolve the final
        # parents now, before the full-entry budget check, including probes.
        upvh = child(child(full, "NONR"), "UPVH")
        data = payload(stream, upvh)
        upvh.payload = (
            generated_lights.rebuild(data, light_entries) if light_entries else generated_lights.refresh_flags(data)
        )
    if dmg is not None and not opts.skip_full and rcache is None:
        # Full-entry lookup caches are keyed by id(full_field); exterior uses ext_field.
        dmg.__dict__.pop("_disp_cache", None)
        dmg.__dict__.pop("_uv1_cache", None)
    if opts.paint and not opts.skip_full:
        from dsfforza.convert import paint

        # Leave room under the NONR buffer for handling edits made after this.
        report["paint"] = paint.install(stream, full, paint_colours, nonr_limit=NONR_LIMIT[0] - 0x400)
        log(f"paint: {report['paint'].get('installed')} factory colours (host had {report['paint'].get('host_count')})")

    # port_car first retries without optional damage geometry at the same detail.
    if (
        opts.full_check is not None
        and opts.textures
        and not opts.skip_full
        and not report.get("damage", {}).get("forzavista")
    ):
        decals.fit(full, report["decals"], opts.full_check, log)
    full_already_over = (
        not opts.full_only and not opts.skip_full and opts.full_check is not None and bool(opts.full_check(full))
    )
    if full_already_over:
        report["full_already_over"] = True
        return report

    if not opts.full_only and exterior_first:
        build_exterior()

    if cf is not None:
        from dsfforza.convert import cockpit

        vo3d_data = payload(stream, child(child(full, "NONR"), "VO3D"))
        # Kind-1 interior shell and chase-cabin occluders use stowed geometry only,
        # so hidden raised pop-up pods (vmask == 0) never bake statically onto the hood.
        stowed_car = replace(car, body=[s for s in car.body if s.name not in swap_up_set]) if swap_up_set else car
        if not exterior_first:
            from dsfforza.convert.cockpit.chase import ChaseCabin, chase_camera, occlusion_sections

            chase_dist, chase_h = chase_camera(vo3d_data)
            chase = ChaseCabin(
                place,
                stowed_car.body,
                opts.exterior_lod,
                chase_distance=chase_dist,
                chase_height=chase_h,
                exterior=occlusion_sections([s for s in chase_body[0] if s.name not in swap_up_set], partial_panels),
            )
        if opts.full_only:  # the interior entry stays the host's (a size check of the full entry)
            interior_report = {"skipped": "full_only"}
        else:
            import copy as _copy

            paint_uv = tex_ext.paint_uv if tex_ext is not None else PAINT_UV
            g_skin, interior_links = _interior_glass_bindings(dmg, car, opts, links)
            bonnet_s9, bonnet_lid_owners = _interior_bonnet_binding(dmg, car)
            g_skin_key = tuple(sorted(g_skin.items())) if g_skin else ()
            popup_key = (
                tuple((p.slot, p.model, p.section) for p in cf.popup_panels),
                (cf.popup_swap.down_skin, cf.popup_swap.up_skin) if cf.popup_swap is not None else None,
            )
            shared_decal_uids: dict[str, list[bytes]] | None = None
            if shared_nodamage_uids:
                from dsfforza.convert import forza_materials as fm

                shared_decal_uids = {fm.COCKPIT_MAIN[fm.NODAMAGE]: shared_nodamage_uids}
                if not cf.lod0_atlases:
                    shared_decal_uids[fm.NODAMAGE] = shared_nodamage_uids
            int_key = (
                "interior_built",
                opts.exterior_lod,
                paint_uv,
                g_skin_key,
                bonnet_s9,
                tuple(sorted((interior_links or {}).items())),  # per-face redirects can differ for equal skins
                popup_key,
                bool(chase),
                bool(opts.textures),
                bool(dmg is not None),
                tuple(active_bases),
                tuple(shared_nodamage_uids),
            )
            if rcache is not None and int_key in rcache:
                saved_children, saved_report, saved_chase = rcache[int_key]
                interior.children = _copy.deepcopy(saved_children)
                interior_report = _copy.deepcopy(saved_report)
                chase = saved_chase
            else:
                if getattr(stowed_car, "scene", None) is not None:
                    from dsfforza.convert import fh4_emboss

                    fh4_emboss.attach_pool_tangents(cf.static.values(), stowed_car.scene.rake_pose)
                interior_report = cockpit.convert_interior(
                    stream,
                    interior,
                    stowed_car,
                    cf,
                    place,
                    seed,
                    paint_uv,
                    opts.cockpit_opts or cockpit.CockpitOptions(),
                    host_cp.wheel_skin,
                    log=log,
                    glass_links=interior_links,
                    glass_skin=g_skin,
                    bonnet_skin=bonnet_s9,
                    bonnet_lid_owners=bonnet_lid_owners,
                    layout=layout,
                    lights_template=lights_template(stream, full) if opts.textures else None,
                    chase=chase,
                    vo3d_data=vo3d_data,
                    backing_vo3d_data=opts.backing_camera_vo3d,
                    native_trim_lods=exp_lods if opts.textures else frozenset(),
                    base_textures=active_bases,
                    shared_decal_uids=shared_decal_uids,
                )
                if dmg is not None:  # the shell's paint samples the decal atlas at UV1 too
                    dmg.interior_uv1(stream, interior)
                # The engine picks each needle's transform by semantic 8's gauge id; any
                # pass that rewrites it leaves the needles static.
                needle_ids = cockpit.needle_gauge_ids(stream, interior)
                # Digital displays (digital_dash) draw from the needle buffer with ids 1..7.
                allowed = set(cockpit.GAUGE_IDS.values()) | (
                    set(range(1, 8)) if "digital_displays" in interior_report else set()
                )
                stray = sorted(k for k in needle_ids if k not in allowed)
                if stray:
                    raise ValueError(
                        f"interior needle vertices with gauge ids {stray[:6]} (not in "
                        f"{sorted(cockpit.GAUGE_IDS.values())}): the needles would not turn"
                    )
                interior_report["needle_ids"] = {str(int(k)): n for k, n in sorted(needle_ids.items())}
                if rcache is not None:
                    rcache[int_key] = (
                        _copy.deepcopy(interior.children),
                        _copy.deepcopy(interior_report),
                        chase,
                    )
        log(
            f"cockpit: eye {tuple(round(c, 3) for c in eye)} (anchor {cf.anchor_source}, "
            f"offset {cf.offset}, {cf.offset_source}); "
            f"wheel {hier['steering']['centre']}; VO3D 430..435 = "
            f"{', '.join(f'{v:.3f}' for v in camera.values())}"
        )
        report["cockpit"] = {
            "eye": [round(c, 4) for c in eye],
            "eye_forza": [round(c, 4) for c in cf.eye],
            "eye_anchor": [round(c, 4) for c in cf.eye_anchor] if cf.eye_anchor is not None else None,
            "anchor_source": cf.anchor_source,
            "eye_offset": list(cf.offset),
            "eye_source": cf.offset_source,
            "wheel_offset": list(cf.wheel_offset),
            "wheel_rotation": cf.wheel_rotation,
            "vo3d": {str(k): round(v, 4) for k, v in {**camera, **gauge_vo3d}.items()},
            "hierarchy": hier,
            "interior": interior_report,
        }
    if not opts.full_only and not exterior_first:
        build_exterior_with_cabin(chase)  # after the interior: its cabin's atlas is planned there
    tex_ext = None
    chase = None
    if opts.textures:
        from dsfforza.convert import forza_materials as fm

        for k in [k for k in fm._DECODED if k[0].lower().endswith("_lod0.xds")]:
            fm._DECODED.pop(k, None)
    # Hosts with more than one chassis record (172 and 38 other vanilla cars) draw a
    # variant part instead of part 0: give those parts the body too (src/dsfforza/convert/chassis_variants.py).
    from dsfforza.convert import chassis_variants

    report["chassis_variants"] = chassis_variants.fill(
        stream,
        full,
        interior if cf is not None and not opts.full_only else None,
        None if opts.full_only else exterior,
        seed,
        log=log,
        full_rebuilt=not opts.skip_full,
        full_draw_delta=variant_delta,
    )
    tint = (
        wheel_blur_tint
        if not opts.skip_full
        else (tex_full.texturing.wheel_blur_tint if tex_full is not None else None)
    )
    if blur_disc is not None:
        report["wheel_blur"] = {
            "lods": {sub.lod: "always" if sub.always else "fade" for sub in blur_disc.subsections},
            "picture": tint is not None,
        }
    if tint is not None and blur_disc is not None and not opts.skip_full:  # no disc (--no-wheel-blur): nothing to tint
        from dsfforza.convert import paint

        report["wheel_blur"]["colour"] = [round(c, 3) for c in tint]
        if not paint.set_wheel_blur_colour(stream, full, tint):
            log("wheel blur: the host has no g_vec4WheelBlurColour; the disc keeps the material's white")
    return report


def entry_sizes(vehc: Entry) -> dict[str, int]:
    """Serialized size of a VEHC's children (MDXN, NONR), edits included."""
    return {c.tag: entry_size(c) for c in vehc.children}
