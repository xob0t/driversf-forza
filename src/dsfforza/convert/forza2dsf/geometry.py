"""add_geometry: Forza sections into a Builder at one LOD."""

from __future__ import annotations

from dsfforza.convert.forza2dsf.builder import ROLE_OF, SHARED, Builder, NewSub
from dsfforza.convert.forza2dsf.materials import (
    CHROME,
    GLASS,
    PAINT,
    PAINT_UV,
    PLATE_TECHNIQUE,
    TRIM,
    TRIM_UV,
    chrome_uv,
    material_for,
)
from dsfforza.convert.forza2dsf.vertices import (
    DEFAULT_AO,
    FORZA_AO_FULL,
    GLASS_RECT,
    INTERIOR_GLASS_RECT,
    RIGID,
    SKY_FLOOR,
    SKY_RANGE,
    Placement,
    _pool_has_ao,
    encode_vertices_batch,
    glass_link,
    vertex_sky,
)
from dsfforza.convert.forza2dsf.wheels import (
    WHEEL_BLUR_ALWAYS,
    WHEEL_BLUR_FADE_IN,
    WHEEL_BLUR_SECTION,
    WHEEL_BLUR_SKY,
    WHEEL_UV,
    TyreMap,
    is_blur_disc,
    is_rotor,
    wheel_lod,
    wheel_material,
    wheel_normal,
    wheel_point,
    wheel_role,
    wheel_skies,
)


def build_glass_slots(sections, lod: int, place: Placement, *, textures=None, shared: dict | None = None):
    """Build glass.SlotMapper once over all glass subsections of `sections` at `lod`."""
    from dsfforza.convert import glass

    textured = textures is not None
    shared = SHARED if shared is None else shared
    glass_materials = {GLASS} | ({shared["glass"]} if shared.get("glass") else set())
    slots = glass.SlotMapper()
    p_point = place.point
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            if textured:
                material = textures.material(section, sub, shared)
            else:
                material = material_for(sub.material)
                material = shared.get(ROLE_OF[material], material) if material in ROLE_OF else material
            if material in glass_materials:
                pool = section.vertices_for(sub)
                for tri in sub.triangles():
                    slots.add(section.name, [p_point(pool[i].position) for i in tri], sub.material)
    return slots


def add_geometry(
    builder: Builder,
    sections,
    lod: int,
    place: Placement,
    wheel: bool,
    textures=None,
    merge: bool = False,
    shared: dict | None = None,
    skin: dict[str, bytes] | None = None,
    glass_links: dict | None = None,
    glass_rect: tuple[float, float, float, float] = GLASS_RECT,
    lamps=None,
    keep=None,
    wheel_fit: tuple[float, float] = (1.0, 1.0),
    exposed: bool = False,
    host_glass=None,
    *,
    sub_tris: dict[int, list] | None = None,
    glass_slots=None,
) -> list[NewSub]:
    """Add every subsection of `sections` at Forza `lod`, one DSF submodel per
    (section, material), and return the submodels.

    wheel: the sections are the Forza wheel model: turned into DSF's wheel frame
    (wheel_point, scaled by wheel_fit), Forza's blur sections left out (wheel_blur_section's
    disc, among the sections, fades in instead). `lod` goes through
    wheel_lod; the tyre is on the shared tyre material, unwrapped onto the vanilla
    tread strip and sidewall ring (TyreMap). Rims sample the car's wheel texture
    through `textures` (planned with the wheel, wheel_material), else they are on
    the shared tyre material with a swatch per wheel_role.

    textures: a dsf_materials.Binding (see dsf_materials.prepare). Lamps,
    badges and interior then use the entry's Chassis/Lights materials with UVs
    in the converted atlas, other parts DSF's shared materials by
    forza_materials role, and paint points at the atlas's plain texel.
    merge: one submodel per material across all sections (split at 64K
    vertices), for fewer render objects when the sections share a MODL part.
    shared: role -> material UID map instead of SHARED (the interior entry
    uses its host's own paint and glass). skin: section name -> vertex
    semantic 9 bytes (`encode_vertices_batch`), e.g. the steering wheel's hierarchy node.
    glass_links: {"front": s9, "rear": s9} (host_glass_links): windscreen and
    rear-window triangles are bound to the host's glass-panel records like
    vanilla glass, instead of the chassis. glass_rect: GLASS_RECT (default) maps
    each window onto its slot of the glass texture (glass.SlotMapper);
    INTERIOR_GLASS_RECT (the interior entry) lays each window out like vanilla
    interior glass (glass.InteriorGlass; per-window report in
    builder.interior_glass), with the cracks and shards of the vanilla windows
    they match (host_glass: glass.donor_library)."""
    textured = textures is not None
    tyre_map = skies = None
    if wheel:
        lod = wheel_lod(sections, lod)
        skies = wheel_skies([s for s in sections if s.name != WHEEL_BLUR_SECTION], lod, wheel_fit)
        tyre_map = TyreMap.build(
            [
                [wheel_point(s.vertices_for(sub)[i].position, wheel_fit) for i in t]
                for s in sections
                for sub in s.subsections
                if sub.lod == lod and wheel_role(sub.material) == "tyre"
                for t in sub.triangles()
            ]
        )
    shared = SHARED if shared is None else shared
    glass_materials = {GLASS} | ({shared["glass"]} if shared.get("glass") else set())
    skin = skin or {}
    batches: list[dict[bytes, list]] = []  # per batch: material -> [(section, sub)]
    for section in sections:
        if not merge or not batches:
            batches.append({})
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            if wheel:
                material = wheel_material(textures, section, sub, shared)
            elif textured:
                material = textures.material(section, sub, shared)
            else:
                material = material_for(sub.material)
                material = shared.get(ROLE_OF[material], material) if material in ROLE_OF else material
            if material is None:
                continue
            batches[-1].setdefault(material, []).append((section, sub))
    # Exterior/full glass: each window mapped by its own shape onto its panel
    # slot of the glass texture (src/dsfforza/convert/glass.py), from all of the section's
    # glass triangles, so per-panel calls (keep) agree on the mapping.
    slots = glass_slots
    if slots is None and not wheel and glass_rect == GLASS_RECT:
        from dsfforza.convert import glass

        slots = glass.SlotMapper()
        for groups in batches:
            for material, items in groups.items():
                if material in glass_materials:
                    for section, sub in items:
                        pool = section.vertices_for(sub)
                        for tri in sub.triangles():
                            slots.add(section.name, [place.point(pool[i].position) for i in tri], sub.material)
    # Interior glass (glass_rect=INTERIOR_GLASS_RECT): collected per window and
    # rebuilt in the vanilla interior layout (glass.InteriorGlass: smear surface,
    # and the host window's crack lines for states 1-2 and rim shards for state 3),
    # each window on its own s9 so the panel's crack state shows from the cockpit.
    import math

    interior_glass = not wheel and glass_rect == INTERIOR_GLASS_RECT
    added = []
    paint_mats = {PAINT, shared.get("paint")}
    trim_mats = {TRIM, shared.get("trim")}
    chrome_mats = {CHROME, shared.get("chrome")}
    paint_uv_val = textures.paint_uv if textured else PAINT_UV
    sub_uv_getter = getattr(textures, "sub_uv_fn", None) if textured else None
    p_point = place.point
    p_normal = place.normal
    sqrt = math.sqrt
    for groups in batches:
        for material, items in groups.items():
            stride = builder.layout[material][0]
            v_pos: list = []
            v_uv0: list = []
            v_uv1: list = []
            v_nrm: list = []
            v_s9: list[bytes] = []
            v_sky: list[float] = []
            remap: dict = {}
            tris_flat: list[int] = []
            window = None
            is_glass = material in glass_materials
            is_paint = material in paint_mats
            is_trim = material in trim_mats
            is_chrome = material in chrome_mats
            if interior_glass and is_glass:
                from dsfforza.convert import glass

                window = glass.InteriorGlass(host=host_glass)

            def flush():  # called within this iteration only
                if tris_flat:  # noqa: B023
                    raw = encode_vertices_batch(stride, v_pos, v_uv0, v_uv1, v_nrm, v_s9, v_sky)  # noqa: B023
                    added.append(builder.add_flat(material, raw, tris_flat))  # noqa: B023
                v_pos.clear()  # noqa: B023
                v_uv0.clear()  # noqa: B023
                v_uv1.clear()  # noqa: B023
                v_nrm.clear()  # noqa: B023
                v_s9.clear()  # noqa: B023
                v_sky.clear()  # noqa: B023
                remap.clear()  # noqa: B023
                tris_flat.clear()  # noqa: B023

            do_glass_links = bool(glass_links and is_glass and not wheel)
            do_slots = bool(slots is not None and is_glass)
            for section, sub in items:
                if sub_tris is not None:
                    tri_pairs = sub_tris.get(id(sub))
                    if not tri_pairs:
                        continue
                else:
                    tri_pairs = None
                pool = section.vertices_for(sub)
                pool_id = id(pool)
                has_ao = _pool_has_ao(pool)
                x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
                role = wheel_role(sub.material) if wheel else None
                # Shared chrome: its grey's texel (bare metal's own, chrome_uv); in the vertex
                # key, so metal of two greys on one vertex pool keeps both.
                grey_uv = chrome_uv(sub.material) if is_chrome else None
                base_s9 = skin.get(section.name, RIGID)
                disc = wheel and is_blur_disc(sub)  # wheel_blur_section: fades in, or always drawn
                if disc:
                    base_s9 = WHEEL_BLUR_ALWAYS if getattr(sub, "always", False) else WHEEL_BLUR_FADE_IN
                is_plate = sub.material == PLATE_TECHNIQUE
                shown = getattr(sub, "exposed_uv", None) if exposed and not wheel else None
                use_tex = textured and not (wheel and is_rotor(sub))
                if use_tex:
                    uv_fn = (
                        sub_uv_getter(section, sub)
                        if sub_uv_getter is not None
                        else (lambda k_, raw_, _s=section, _u=sub: textures.triangle_uvs(_s, _u, k_, raw_))
                    )
                else:
                    uv_fn = None
                do_tyre = tyre_map is not None and role == "tyre"
                do_lamps = lamps is not None and not wheel
                sub_key = (pool_id, x_off, x_scale, y_off, y_scale, role, shown, grey_uv)
                for k, tri in tri_pairs if tri_pairs is not None else enumerate(sub.triangles()):
                    if keep is not None and not keep(section, sub, k, tri):
                        continue  # damage.DamagePlan: another panel's triangle
                    if merge and len(v_pos) > 0xFFFF - 3:
                        flush()
                    if uv_fn is not None:
                        uvs, tag = uv_fn(k, [pool[i].uv0 for i in tri])
                        if tag == "drop":
                            continue  # alpha-tested away in Forza (dsf_materials.DROP)
                    else:
                        uvs, tag = None, None
                    s9 = base_s9
                    if do_glass_links:
                        s9 = glass_link(
                            glass_links,
                            section.name,
                            [p_point(pool[i].position) for i in tri],
                            [p_normal(pool[i].normal) for i in tri],
                            s9,
                        )
                    if do_lamps:
                        s9 = lamps.s9(sub, k, s9)  # lights.LampPlan: light id + 1 in byte 2
                    if window is not None:
                        normals = [p_normal(pool[i].normal) for i in tri]
                        window.add(
                            section.name,
                            [p_point(pool[i].position) for i in tri],
                            normals,
                            [vertex_sky(pool[i], pool, n) for i, n in zip(tri, normals)],
                            s9,
                            sub.material,
                        )
                        continue
                    pane = None  # glass: the window (slot group) this triangle belongs to
                    if do_slots:
                        pane = slots.classify(section.name, [p_point(pool[i].position) for i in tri], sub.material)[1]
                    tyre_uv = None  # tyre: tread strip / sidewall ring UVs for this triangle (TyreMap)
                    if do_tyre:
                        tyre_uv = [
                            (round(u, 5), round(w, 5))
                            for u, w in tyre_map.uvs([wheel_point(pool[i].position, wheel_fit) for i in tri])
                        ]
                    for n, i in enumerate(tri):
                        key = (sub_key, i, tag, s9, pane, tyre_uv[n] if tyre_uv else None)
                        idx = remap.get(key)
                        if idx is None:
                            v = pool[i]
                            pos = wheel_point(v.position, wheel_fit) if wheel else p_point(v.position)
                            uv0 = uvs[n] if uvs else (v.uv0[0] * x_scale + x_off, v.uv0[1] * y_scale + y_off)
                            uv1 = v.uv1
                            if disc and tag is None:
                                uv0 = v.uv1  # the shared SpokeDisc texture, mapped like vanilla discs
                            elif wheel and tag is None:
                                uv0 = tyre_uv[n] if tyre_uv else WHEEL_UV[role]
                            elif is_plate:
                                uv0 = v.uv0  # the plate in the shared paint atlas (src/dsfforza/convert/plates.py)
                            elif is_paint:
                                # The paint shader overlays the chassis texture: a plain texel.
                                uv0 = paint_uv_val
                            elif is_glass and pane is not None:
                                uv0 = slots.uv(pane, pos)  # the window's own slot (src/dsfforza/convert/glass.py)
                            elif is_trim:
                                uv0 = TRIM_UV
                            elif is_chrome:
                                uv0 = grey_uv
                            elif tag is not None:
                                uv1 = uv0  # atlas-textured; the Lights material's UV1 feeds its decal map
                            if shown:
                                uv0 = shown
                            idx = len(v_pos)
                            remap[key] = idx
                            normal = wheel_normal(v.normal, wheel_fit) if wheel else p_normal(v.normal)
                            sky = skies.get((pool_id, i)) if skies is not None else None
                            if disc:
                                sky = WHEEL_BLUR_SKY
                            if sky is None:
                                ao = min(1.0, v.extra[0] / FORZA_AO_FULL) if has_ao else DEFAULT_AO
                                nx, ny, nz = normal
                                length = sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                                sky = ao * (SKY_FLOOR + SKY_RANGE * ((1 + ny / length) / 2))
                            v_pos.append(pos)
                            v_uv0.append(uv0)
                            v_uv1.append(uv1)
                            v_nrm.append(normal)
                            v_s9.append(s9)
                            v_sky.append(sky)
                        tris_flat.append(idx)
            if window is not None:
                for corners, _region in window.triangles():
                    if merge and len(v_pos) > 0xFFFF - 3:
                        flush()
                    for pos, uv0, normal, sky, s9 in corners:
                        key = ("glass", (round(pos[0], 5), round(pos[1], 5), round(pos[2], 5)), uv0, s9)
                        idx = remap.get(key)
                        if idx is None:
                            idx = len(v_pos)
                            remap[key] = idx
                            v_pos.append(pos)
                            v_uv0.append(uv0)
                            v_uv1.append(uv0)
                            v_nrm.append(normal)
                            v_s9.append(s9)
                            v_sky.append(sky)
                        tris_flat.append(idx)
                report = getattr(builder, "interior_glass", {})
                report.update(window.report)
                builder.interior_glass = report
            if len(v_pos) > 0xFFFF:
                raise ValueError(f"{items[0][0].name}: {len(v_pos)} vertices in one submodel")
            flush()
    return added
