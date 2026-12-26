"""cockpit.fit: the whole cockpit measurement (CockpitFit) of one car."""

from __future__ import annotations

import math
import struct
from pathlib import Path
from types import SimpleNamespace

from dsfforza.convert.cockpit.displays import dash_needles, digital_displays
from dsfforza.convert.cockpit.geometry import (
    DIGITAL_TECHNIQUES,
    GAUGE_IDS,
    LIGHT_SECTIONS,
    MAIN_CABIN,
    SKIP_SECTIONS,
    SPEED_DIAL_PARAM,
    SPEED_FLOOR_PARAM,
    STUB_EXTENT,
    STUB_TRIANGLES,
    CockpitFit,
    CockpitOverrides,
    Wheel,
    _mean,
    calibrate_gauge,
    cockpit_overrides,
    cockpit_parts,
    eye_anchor,
    eye_point,
    fit_wheel,
    forza_dial_limits,
    gauge_ticks,
    header_gauge,
    header_wheel,
    parked_gauge_param,
    promote_lod,
    rotate_about,
    section_points,
    transform_cockpit_wheel,
    with_display_faces,
)
from dsfforza.formats import carbin


def _cockpit_header_data(
    folder: Path | None, name: str, version: int
) -> tuple[
    dict[str, carbin.HeaderGauge],
    tuple[float, float, float] | None,
    tuple[float, float, float] | None,
    tuple[float, float, float] | None,
]:
    """Read the 15-entry Gauges table, CDriverControls hand midpoint,
    SteeringWheelPositionLOD0, and SteeringWheelAxisLOD0 from
    <folder>/<name>_cockpit.carbin's header."""
    if folder is None:
        return {}, None, None, None
    from dsfforza.convert import forza2dsf

    path = forza2dsf.find_file(folder, f"{name}_cockpit.carbin")
    if path is None:
        return {}, None, None, None
    # Read just the header prefix (all 15 gauge entries end by 0x490; hands 0x1C8..0x1EC;
    # wheel pos 0x228..0x23C; wheel axis 0x238..0x24C).
    with path.open("rb") as fh:
        head = fh.read(0x500)
    if len(head) >= 4 and struct.unpack_from(">I", head)[0] in (2, 5):
        wheel_pos = carbin.read_header_wheel_position(head, version)
        wheel_axis = carbin.read_header_wheel_axis(head, version)
        if wheel_pos is None or wheel_axis is None:
            wheel_pos = wheel_axis = None
    else:
        wheel_pos = wheel_axis = None
    return (
        carbin.read_header_gauges(head, version),
        carbin.read_header_hand_midpoint(head, version),
        wheel_pos,
        wheel_axis,
    )


def _fit_cockpit_wheel(
    static: dict[str, carbin.Section],
    wheel_source: str,
    hdr_wheel_pos: tuple[float, float, float] | None,
    hdr_wheel_axis: tuple[float, float, float] | None,
    ov: CockpitOverrides,
) -> tuple[Wheel, Wheel]:
    """Return `(raw_wheel, wheel)` for `static['steering_wheel']`, applying Forza's
    CockpitWheelPosition/RotationOffset when `wheel_source == 'cockpit'` and keeping
    the authored `(SteeringWheelPositionLOD0, SteeringWheelAxisLOD0)` pair across the
    override transform (falling back to PCA `fit_wheel` only when header data is absent)."""
    sw = static["steering_wheel"]
    raw_wheel = header_wheel(sw, hdr_wheel_pos, hdr_wheel_axis) if wheel_source == "cockpit" else fit_wheel(sw)
    wheel = raw_wheel
    if wheel_source == "cockpit":
        pivot = hdr_wheel_pos if hdr_wheel_pos is not None else raw_wheel.centre
        moved = transform_cockpit_wheel(sw, pivot, ov.wheel_pos, ov.wheel_rot)
        if moved is not sw:
            static["steering_wheel"] = moved
            if hdr_wheel_pos is not None and hdr_wheel_axis is not None:
                moved_pos = (
                    hdr_wheel_pos[0] + ov.wheel_pos[0],
                    hdr_wheel_pos[1] + ov.wheel_pos[1],
                    hdr_wheel_pos[2] - ov.wheel_pos[2],
                )
                moved_axis = (
                    rotate_about(hdr_wheel_axis, (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), -math.degrees(ov.wheel_rot))
                    if ov.wheel_rot != 0.0
                    else hdr_wheel_axis
                )
                wheel = header_wheel(moved, moved_pos, moved_axis)
            else:
                wheel = fit_wheel(moved)
    return raw_wheel, wheel


def _resolve_gamedbs(gamedbs: list[Path], folder: Path | None) -> list[Path]:
    valid_dbs = [Path(db) for db in gamedbs if db and Path(db).exists()]
    if not valid_dbs and folder is not None:
        from dsfforza.convert import paint as paint_mod

        found_db = paint_mod.find_gamedb(Path(folder))
        if found_db is not None:
            valid_dbs = [found_db]
    return valid_dbs


def is_stub(sections: list[carbin.Section]) -> bool:
    """FH1 ships placeholder cockpit carbins for some cars (Dodge Durango,
    Chevrolet Express): every section is a 17-vertex box about 0.2 m wide."""
    import numpy as np

    total_pts = 0
    interior = 0
    lo_x = lo_y = lo_z = float("inf")
    hi_x = hi_y = hi_z = float("-inf")
    for s in sections:
        is_int = s.name.lower() == "interior"
        used_by_pool: dict[int, tuple[object, list]] = {}
        for sub in s.subsections:
            if sub.lod != 0:
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            total_pts += len(t_arr) * 3
            if is_int:
                interior += len(t_arr)
            pool = s.vertices_for(sub)
            used_by_pool.setdefault(id(pool), (pool, []))[1].append(t_arr.ravel())
        for pool, parts in used_by_pool.values():
            idx = np.unique(parts[0] if len(parts) == 1 else np.concatenate(parts))
            pts = carbin.pool_arrays(pool)[0][idx]
            lo = pts.min(axis=0)
            hi = pts.max(axis=0)
            if lo[0] < lo_x:
                lo_x = float(lo[0])
            if lo[1] < lo_y:
                lo_y = float(lo[1])
            if lo[2] < lo_z:
                lo_z = float(lo[2])
            if hi[0] > hi_x:
                hi_x = float(hi[0])
            if hi[1] > hi_y:
                hi_y = float(hi[1])
            if hi[2] > hi_z:
                hi_z = float(hi[2])
    # FH1 Taurus SHO: 17 sections of 8 triangles each, spread over the cabin.
    if total_pts < 3 * STUB_TRIANGLES or interior < 100:
        return True
    return max(hi_x - lo_x, hi_y - lo_y, hi_z - lo_z) < STUB_EXTENT


def fit(
    sections: list[carbin.Section],
    name: str,
    gamedbs: list[Path],
    folder: Path | None = None,
    main_sections: list[carbin.Section] | None = None,
    *,
    hd_dash: bool = False,
    pod_source: bytes | Path | None = None,
    rake_pose: tuple[float, float, float] | None = None,
) -> CockpitFit:
    """Measure the cockpit; `folder` (the extracted car) supplies the
    CarAttribs.xml tick tables for the gauge calibration. `main_sections`
    (the main carbin) stands in when the cockpit carbin is a stub (its
    interior, seats and steering wheel at their finest LOD, main atlases) or
    lacks a steering wheel (the main carbin's, drawn flat). Gauges are Forza's
    needles and what its dash scene draws (digital_displays, dash_needles); a
    readout neither gives gets nothing in its place (research/cockpit.md, "No
    virtual dials")."""
    source, wheel_source, lod0 = "cockpit", "cockpit", True
    dropped: set = set()
    valid_dbs = _resolve_gamedbs(gamedbs, folder)
    main = {s.name.lower(): s for s in (main_sections or [])}
    if is_stub(sections):
        cabin = [promote_lod(main[n.lower()]) for n in MAIN_CABIN if n.lower() in main]
        cabin = [c for c in cabin if c is not None]
        if not any(c.name.lower() == "interior" for c in cabin):
            raise ValueError(f"{name}: cockpit carbin is a stub and the main carbin has no interior section")
        # The main carbin's driver seat carries a baked low-poly driver (DSF seats
        # its own), whose head would sit around the eye: leave that seat out.
        wheel_at = next((c for c in cabin if c.name.lower() == "steering_wheel"), None)
        if wheel_at is not None:
            wx = _mean(section_points(wheel_at))[0]
            dropped = {
                c.name for c in cabin if c.name.lower().startswith("seat") and _mean(section_points(c))[0] * wx > 0
            }
            cabin = [c for c in cabin if c.name not in dropped]
        # forza2dsf passes [] when the car has no cockpit carbin at all.
        source = ("stub" if sections else "no") + " cockpit carbin: main carbin cabin"
        sections = cabin
        lod0 = False
    else:
        # Upgrade parts, as on the outside (forza2dsf.vanilla_sections): the cockpit
        # carbin holds every bonnet the car can wear (Mustang Boss 429: hooda,
        # hoodCIrace, hoodPSrace), all drawn at once over the vanilla one. The
        # Boss's body-colour race scoop hid hooda's black one from the cockpit.
        from dsfforza.convert import forza2dsf

        sections = forza2dsf.vanilla_sections(sections, name=name, gamedb=valid_dbs)
    static, needles = cockpit_parts(sections)
    if "steering_wheel" not in static:
        borrowed = promote_lod(main["steering_wheel"]) if "steering_wheel" in main else None
        if borrowed is None:
            raise ValueError(f"{name}: no steering_wheel section in the cockpit or main carbin")
        borrowed.flat = True  # main-carbin UVs don't fit the cockpit's _LOD0 atlases
        static["steering_wheel"] = borrowed
        wheel_source = "main carbin"
        if source == "cockpit":
            source = "cockpit; steering wheel from the main carbin"
    else:
        wheel_source = "cockpit" if lod0 else "main carbin"
    # Forza's wheel keeps its size in every view: dsfcars.asi [hands] moves the driver's
    # hands onto its rim (grip_params), the cockpit arms and the chase views' driver alike.
    version = next((s.version for s in static.values()), 3)
    hdr_gauges, hdr_hand_mid, hdr_wheel_pos, hdr_wheel_axis = (
        _cockpit_header_data(folder, name, version) if lod0 else ({}, None, None, None)
    )
    ov = cockpit_overrides(name, valid_dbs)
    raw_wheel, wheel = _fit_cockpit_wheel(static, wheel_source, hdr_wheel_pos, hdr_wheel_axis, ov)
    anchor, anchor_source = eye_anchor(name, valid_dbs, hdr_hand_mid, raw_wheel, rake_pose=rake_pose)
    eye = eye_point(anchor, ov.eye_offset)
    gauges = {}
    for family, poses in needles.items():
        g = header_gauge(family, poses, hdr_gauges.get(family))
        if g is not None:
            gauges[family] = g
    mirrors = {}
    for s in static.values():
        for tech, side in (("mirrorLeft", "left"), ("mirrorRight", "right")):
            pts = section_points(s, {tech})
            if pts:
                mirrors[side] = _mean(pts)
    ticks = gauge_ticks(folder)
    limits = forza_dial_limits(name, valid_dbs)
    calibration = {}
    parked_params = {}
    for f in needles:
        if f in GAUGE_IDS:
            if f in gauges:
                calibration[f] = calibrate_gauge(gauges[f], ticks.get(f), limits.get(f))
        else:
            p = parked_gauge_param(f, ticks.get(f), limits)
            if p is not None:
                parked_params[f] = p
    faces = 0
    if lod0:  # the face maps into interior_LOD0; main-carbin cabins have no digital_gauge
        for n, s in static.items():
            static[n], k = with_display_faces(s)
            faces += k
    digital_plan, digital_report = None, {}
    forza = SimpleNamespace(redline=limits["redline"]) if lod0 and "redline" in limits else None
    if lod0 and folder is not None:
        # Forza's digital displays, live through DSF's digital dials (digital_dash); a
        # display only on the steering wheel on a virtual display (wheel_display_pod).
        sight = [s for n, s in static.items() if n not in SKIP_SECTIONS and not LIGHT_SECTIONS.search(n)]
        digital_plan, digital_report, extra = digital_displays(
            static, eye, folder, forza, wheel, gauges, version, sight, hd_dash=hd_dash, pod_source=pod_source
        )
        static.update(extra)
        if digital_plan is not None:
            for g, cal in dash_needles(digital_plan, version):
                if g.family not in gauges:  # Forza's own needle first
                    gauges[g.family], calibration[g.family] = g, cal
                    needles[g.family] = {"min": g.rest}
    digital = sum(
        len(carbin.sub_tri_array(sub))
        for s in static.values()
        for sub in s.subsections
        if sub.lod == 0 and sub.material.lower() in DIGITAL_TECHNIQUES
    )
    return CockpitFit(
        wheel,
        gauges,
        eye,
        ov.eye_offset,
        ov.source,
        mirrors,
        static,
        needles,
        calibration,
        digital,
        source,
        wheel_source,
        lod0,
        dropped,
        display_faces=faces,
        digital_plan=digital_plan,
        digital_displays=digital_report,
        eye_anchor=anchor,
        anchor_source=anchor_source,
        wheel_offset=ov.wheel_pos if wheel_source == "cockpit" else (0.0, 0.0, 0.0),
        wheel_rotation=ov.wheel_rot if wheel_source == "cockpit" else 0.0,
        parked_params=parked_params,
    )


def gauge_params(cf: CockpitFit, *, provides: tuple[str, ...] = ()) -> dict[int, float]:
    """VO3D: the speedometer stops at its last mark (p605), from 0 (p606). Digital
    speed digits read the same clamped value: without a needle they go to 255 mph."""
    cal = cf.calibration.get("speed")
    if cal:
        return {SPEED_DIAL_PARAM: float(cal.dial_max), SPEED_FLOOR_PARAM: 0.0}
    if "speed" in cf.digital_displays.get("provides", ()) or "speed" in provides:
        return {SPEED_DIAL_PARAM: 255.0, SPEED_FLOOR_PARAM: 0.0}
    return {}
