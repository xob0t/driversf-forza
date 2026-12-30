"""Read a complete stock FH4 car for the DSF converter."""

from __future__ import annotations

import contextlib
import zipfile

from dsfforza.convert import fh4_aero, fh4_calipers, fh4_doors, fh4_gauges, fh4_needles, fh4_paint
from dsfforza.convert.forza2dsf.car import BodySections, ForzaCar, SceneInputs, tyre_centre

from .clips import _panel_groups_fn, dial_inputs, gauges, popups
from .locators import exhaust_locators, pitch_exhaust_locators
from .parts import read_parts
from .plates import plate_locators
from .scene import Library, member, palette, reader, scene_file
from .sheets import Sheets
from .wheels import (
    _apply_rake_pitch,
    _bind_rear,
    _nominal_tyre,
    _placeholders,
    _rake_pose,
    _shared_rim,
    dimensions,
    tyre_sources,
)


def _section_tyre_centre(sections, name: str, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    sec = sections.get(name)
    if sec is None or not any(sub.material == "tire" and sub.indices for sub in sec.subsections):
        return fallback
    return tyre_centre([sec])


def read_car(cars, folder, spec, *, layout=None, database=None):
    from dsfforza.convert import fh4_spinners

    ns = reader()
    sheets = Sheets(ns)
    sections = {}
    cabin = {}
    pivots = {}
    with contextlib.ExitStack() as stack:
        z = stack.enter_context(zipfile.ZipFile(cars / (spec.media + ".zip")))
        scene = scene_file(ns, z, spec.media)
        if scene.ordinal != spec.ordinal:
            raise ValueError("FH4 ordinal disagrees with specifications")
        mfr_data = z.read(member(z, "ManufacturerColors.bin"))
        colours, ns["manufacturer_groups"], ns["manufacturer_materials"] = (
            palette(mfr_data),
            fh4_calipers.parse_manufacturer_groups(mfr_data),
            fh4_paint.parse_manufacturer_materials(mfr_data),
        )
        has_clips = any(
            n.lower() in ("animations/headlightl_open.gr2", "animations/headlightr_open.gr2") for n in z.namelist()
        )
        lib = Library(stack, cars, z, ns, spec.media)
        hidden = _placeholders(lib, scene)
        tyres = tyre_sources(cars, spec, hidden=hidden)
        clips = {}
        inputs = dial_inputs(z, spec.speed_kmh, spec.tach_rpm, clips=clips)
        backing = []
        forzavista = []
        door_panes = set()
        door_bones = set()
        aero = fh4_aero.prepare(z)
        displays = read_parts(
            lib,
            scene,
            tyres,
            spec,
            sheets,
            sections,
            cabin,
            pivots,
            has_clips=has_clips,
            hidden=hidden,
            inputs=inputs,
            backing=backing,
            archive=z,
            door_panes=door_panes,
            door_bones=door_bones,
            forzavista=forzavista,
            aero=aero,
        )
        door_hinges = fh4_doors.panel_hinges(z, door_bones, lib=lib, scene=scene)
        right_spinners = fh4_spinners.read(lib, scene, spec, sections, hidden)
        locators = plate_locators(lib, scene)
        exhaust_locs = exhaust_locators(z, scene)

        front_tc = _section_tyre_centre(sections, "wheel", (0.0, 0.0, 0.0))
        rear_tc = _section_tyre_centre(sections, "rear_wheel", front_tc)
        scene_calipers = fh4_calipers.read(
            lib,
            scene,
            spec,
            hidden=hidden,
            mfr_data=mfr_data,
            front_tyre_centre=front_tc,
            rear_tyre_centre=rear_tc,
            database=database,
        )
        panel = fh4_gauges.find(ns, z, spec.media, displays)
        tracks = popups(z, pivots) if has_clips else {}
        inputs, pivots, cabin = fh4_needles.corrected_dials(
            z, inputs, pivots, cabin, clips, speed_kmh=spec.speed_kmh, tach_rpm=spec.tach_rpm
        )
        dials = dict(gauges(inputs, pivots, cabin))
    missing = {"body", "interior", "steering_wheel", "wheel"} - sections.keys()
    if missing:
        raise ValueError(f"Missing stock sections: {sorted(missing)}")
    sheets.finish()
    wheel = [sections.pop("wheel")]
    rear = sections.pop("rear_wheel", None)
    body_list = list(sections.values())
    w_f, r_f = _nominal_tyre(spec.tyre)
    w_r, r_r = _nominal_tyre(spec.rear_tyre or spec.tyre)
    cabin_list = list(cabin.values())
    rake = _rake_pose(layout, r_f, r_r)
    rake_pose = None
    if rake is not None and abs(rake[2]) > 1e-6:
        _apply_rake_pitch(
            body_list,
            cabin_list,
            [*backing, *forzavista],
            dials,
            tracks,
            rake[0],
            rake[1],
            rake[2],
            door_hinges=door_hinges,
            plate_locators=locators,
        )
        exhaust_locs = pitch_exhaust_locators(exhaust_locs, rake[0], rake[1], rake[2])
        rake_pose = (rake[0], rake[1], rake[2])
    body = BodySections(body_list, exhaust_locators=tuple(exhaust_locs))
    inputs = SceneInputs(
        cabin_list,
        dials,
        colours,
        _panel_groups_fn(tracks, aero, rake_pose),
        digital_panel=panel,
        exterior_backing=backing,
        forzavista=forzavista,
        door_panes=frozenset(door_panes),
        door_bones=frozenset(door_bones),
        door_hinges=door_hinges,
        right_spinners=right_spinners,
        rake_pose=rake_pose,
        plate_locators=tuple(locators),
        exhaust_locators=tuple(exhaust_locs),
        calipers=scene_calipers,
    )
    separate_tyres = tyres[1] is not None
    if rear is not None:
        _bind_rear(inputs, spec, wheel[0], rear, separate_tyres=separate_tyres, shared=_shared_rim(scene, tyres))
    car = ForzaCar(spec.media, folder, body + wheel, body, wheel, scene=inputs)
    front_drawn_radius = inputs.tyres["front"][0] / 2 if inputs.tyres else None
    dims = dimensions(
        scene,
        wheel,
        layout=layout,
        hidden=hidden,
        tyre_widths=(w_f, w_r),
        tyre_radii=(r_f, r_r),
        front_drawn_radius=front_drawn_radius,
    )
    return car, dims, sheets, tracks
