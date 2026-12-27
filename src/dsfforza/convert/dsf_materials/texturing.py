"""Plan the atlas and material assignments for one Forza car."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.atlas import _AtlasMixin
from dsfforza.convert.dsf_materials.base import (
    ART_MIN_SCALE_SHARE,
    ART_TECHNIQUES,
    DEFAULT_PLAIN,
    DEFAULT_SIZE,
    DETAIL_TECHNIQUES,
    PAINT_THROUGH_ALPHA,
)
from dsfforza.convert.dsf_materials.emission import _EmissionMixin
from dsfforza.convert.dsf_materials.gloss import GLOSS_MAX_MATERIALS, _GlossMixin
from dsfforza.convert.dsf_materials.layout import _LayoutMixin
from dsfforza.convert.dsf_materials.optics import _OpticsMixin
from dsfforza.convert.dsf_materials.regions import CABIN_SECTIONS
from dsfforza.convert.dsf_materials.routing import _RoutingMixin
from dsfforza.convert.dsf_materials.tiles import TileWrapped
from dsfforza.convert.dsf_materials.wheel import WHEEL_BLUR_TEXELS, WHEEL_TEXELS, WHEEL_WEIGHT
from dsfforza.convert.dsf_materials.wheel_plan import _WheelPlanMixin
from dsfforza.formats.dds import DEFAULT_MIPS


@dataclass
class Texturing(
    _GlossMixin,
    _WheelPlanMixin,
    _OpticsMixin,
    _LayoutMixin,
    _RoutingMixin,
    _EmissionMixin,
    _AtlasMixin,
):
    """Decides, for one Forza car, which DSF material and UVs each subsection
    gets, and builds the chassis atlas they sample.

    Build it from the sections and LODs that will be converted, then:
      - `material(section, sub)` -> "chassis" / "lights" (textured through the
        atlas) or a forza_materials role (paint, glass, trim, tyre, skip) for
        DSF's shared materials;
      - `triangle_uvs(section, sub, raw_uvs)` -> atlas UVs for one triangle
        and a tag to key shared vertices with;
      - `paint_uv` -> the plain texel paint vertices should point at;
      - `dds(template)` -> the encoded atlas.
    """

    car_dir: Path
    size: tuple[int, int] = DEFAULT_SIZE
    mips: int = DEFAULT_MIPS
    plain: tuple[int, int, int, int] = DEFAULT_PLAIN
    weights: dict[str, float] = field(default_factory=lambda: {fm.NODAMAGE: 1.0, fm.LIGHTS: 1.0, fm.INTERIOR: 1.0})
    # Cockpit carbins (src/dsfforza/convert/cockpit/): the _LOD0 atlases, fm.classify_cockpit,
    # and interior_LOD0 as a third family.
    lod0: bool = False
    classifier: object = None
    families: tuple = (fm.NODAMAGE, fm.LIGHTS)
    fourcc: bytes = b"DXT5"
    # family -> floor: RGB = floor + c * (255 - floor) / 255 (cockpit trims are
    # dark detail maps that Forza's cockpit shaders tint and light).
    lift: dict = field(default_factory=dict)
    # family -> (brightness, saturation) multipliers applied after the lift
    # (cockpit: Forza's flat interior swatches, e.g. the Mustang's pure red,
    # come out far brighter and more saturated under DSF's interior lighting).
    tone: dict = field(default_factory=dict)
    # Opt-in (cockpit): in regions only alpha-tested techniques use, texels
    # below half alpha get this RGBA, since the target material has no alpha
    # test (label decals on light backgrounds otherwise show as plates).
    cutout_colour: tuple | None = None
    # Opt-in (cockpit): family -> RGB written over source texels with alpha
    # below PAINT_THROUGH_ALPHA before anything samples the atlas (alpha kept, so alpha tests
    # still see them as transparent). nodamage_LOD0's alpha-0 texels are
    # paint-through filler (white on most cars, a grey badge background on
    # the Jeep GC SRT8), not trim colour (research/cockpit.md, "Light cockpit
    # trims" and "Cabin trims sample interior_LOD0").
    filler: dict = field(default_factory=dict)
    alpha_only: set = field(default_factory=set)  # (family, region index) used only by alpha-tested tris
    resolved: dict = field(default_factory=dict)  # (id(section), id(sub)) -> SubMaterial
    planned: dict = field(default_factory=dict)  # id(sub) -> (sub, its SubMaterial in plan()); submaterial
    regions: dict = field(default_factory=dict)  # family -> [Region]
    owners: dict = field(default_factory=dict)  # (id(sub), triangle index) -> region index
    solids: dict = field(default_factory=dict)  # key -> (x, y) of a solid cell
    solid_colours: dict = field(default_factory=dict)  # key -> RGBA
    scale: dict = field(default_factory=dict)  # family -> DSF texels per source texel
    src_sizes: dict = field(default_factory=dict)
    atlases: fm.AtlasCache | None = None
    atlas_subs: set = field(default_factory=set)  # id(sub) with triangles in the atlas
    dropped: set = field(default_factory=set)  # (id(sub), triangle index) cut out by alpha
    cutout: set = field(default_factory=set)  # id(sub) entirely cut out by alpha
    wheel_ids: set = field(default_factory=set)  # id(section) of the Forza wheel model (plan(wheels=...))
    art_flat: set = field(default_factory=set)  # id(sub): trim artwork drawn flat (ART_MIN_SCALE_SHARE)
    pack_scale: float = 0.0  # the uniform scale _pack found (before family weights)
    # (id(sub), triangle index) -> (LOD, area in m2, outside the cabin) of atlas triangles (_floors)
    tri_area: dict = field(default_factory=dict)
    raised: dict = field(default_factory=dict)  # (family, region index) -> its floor's DSF texels per m
    use_floors: bool = True  # plan() lays out without the floors while it judges the artwork budget
    wheel_paint: dict = field(default_factory=dict)  # rim technique -> PaintScale applied (_wheel_paint_scale)
    # The wheel's blur disc (WHEEL_BLUR_MAT) and fading sharp rims (WHEEL_RIM_PREFIX):
    # plan(wheel_blur=True) puts the blur ramp in the atlas and routes sharp rims onto
    # FORZA_WheelRim(_Full/_LOD1) so rims fade out cleanly with wheel spin (#974 Part B).
    wheel_blur_enabled: bool = False
    wheel_blur_tint: tuple | None = None  # g_vec4WheelBlurColour RGB (wheel_blur_ramp)
    wheel_blur_params: dict[str, float] | None = None  # FORZA_WheelBlur MACO float params
    wheel_rim_specs: list = field(default_factory=list)  # [WheelRimSpec]
    wheel_rim_map: dict = field(default_factory=dict)  # id(sub) -> index into wheel_rim_specs
    # "front"/"rear" -> the wheel part's fit the build draws that axle's rotor with
    # (forza2dsf conversion's part_fit: axial, radial, tyre centre); prepare(rotor_fits=...).
    # An axle without one: identity, the wheel model at its own size.
    rotor_fits: dict = field(default_factory=dict)
    # Matching brake rotor mode for the blur ramp (True/"full", "plain", False/"none").
    brake_rotors: bool | str = True
    # Exterior only: route Forza lenses, covers, and backing lamps onto v4 GPU GPCH shaders (lamp_shaders.py).
    native_optics: bool = True
    native_decals: bool = False
    optics_mul_specs: list = field(default_factory=list)  # [lamp_shaders.LensMulSpec]
    optics_mul_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_mul_specs
    optics_cov_specs: list = field(default_factory=list)  # [lamp_shaders.CoverSpec]
    optics_cov_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_cov_specs
    optics_cov_dual_end: dict = field(default_factory=dict)  # id(sub) -> (front_cov_idx, rear_cov_idx)
    optics_backing_subs: dict = field(default_factory=dict)  # id(sub) -> lowercase Forza technique (opaque)
    optics_glass_subs: dict = field(default_factory=dict)  # id(sub) -> lowercase Forza technique (translucent)
    optics_glass_behind: dict = field(default_factory=dict)  # id(sub) -> True when behind detail_glass_*
    optics_backing_specs: list = field(default_factory=list)  # [lamp_shaders.BackingSpec] (opaque)
    optics_glass_specs: list = field(default_factory=list)  # [lamp_shaders.BackingSpec] (translucent)
    optics_backing_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_backing_specs
    optics_glass_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_glass_specs
    optics_sub_lb_map: dict = field(default_factory=dict)  # id(sub) -> {light_byte: kind_str} (multi-spec subs)
    optics_sub_info: dict = field(default_factory=dict)  # id(sub) -> (section.name, sub.material)
    # Atlas trims and rims with Forza's specular and reflection draw with copies of the
    # host Lights material (GLOSS_PREFIX, _plan_gloss). With a classifier (the cockpit),
    # only the subsections gloss_filter(section, sub) accepts (the outside parts it holds).
    gloss_enabled: bool = True
    gloss_filter: object = None
    gloss_max: int | None = GLOSS_MAX_MATERIALS  # None for the cockpit, sized after serialization
    gloss: dict = field(default_factory=dict)  # id(sub) -> index into gloss_materials
    gloss_materials: list = field(default_factory=list)  # [GlossMaterial]
    gloss_report: dict = field(default_factory=dict)  # technique -> {material index: triangles}

    # -- planning --
    def plan(
        self,
        sections,
        lods,
        extra_solids: dict | None = None,
        wheels=None,
        wheel_blur: bool = False,
        *,
        pack: bool = True,
        shared_rim=None,
    ) -> Texturing:
        """Resolve every subsection at `lods` and lay out the atlas.
        extra_solids: key -> RGBA cells to reserve as well (`solid_uv(key)`).
        wheels: (wheel sections, their LODs): the Forza wheel model, whose rims
        then sample the car's wheel texture (fm.classify_wheel) through the
        atlas, like the centre caps vanilla wheels draw with the Chassis material.
        Without the wheel texture in the car folder the rims keep their
        swatches (forza2dsf.WHEEL_UV). wheel_blur: the wheel's blur disc
        (forza2dsf.wheel_blur_section, among the wheel sections) samples Forza's
        spinning-wheel picture (fm.WHEEL_BLUR) through the atlas when the car folder
        has it (WHEEL_BLUR_MAT); else it keeps the shared disc."""
        self.wheel_blur_enabled = bool(wheel_blur)
        self.wheel_rim_specs = []
        self.wheel_rim_map = {}
        if self.atlases is None or self.filler or wheels is not None:
            self.atlases = fm.AtlasCache(self.car_dir, lod0=self.lod0)
        work = [(section, lods) for section in sections]
        if wheels is not None and self.wheel_texture():
            if fm.WHEEL not in self.families:
                self.families = tuple(self.families) + (fm.WHEEL,)
            side = max(self.atlases.get(fm.WHEEL)[:2])
            self.weights.setdefault(fm.WHEEL, WHEEL_WEIGHT * min(1.0, WHEEL_TEXELS / side))
            self.wheel_ids |= {id(section) for section in wheels[0]}
            work += [(section, set(wheels[1])) for section in wheels[0]]
            self.wheel_paint = self._wheel_paint_scale(wheels[0], set(wheels[1]), shared_rim=shared_rim)
        blur_slot = None
        if wheels is not None and wheel_blur and self._has(fm.WHEEL_BLUR):
            if fm.WHEEL_BLUR not in self.families:
                self.families = tuple(self.families) + (fm.WHEEL_BLUR,)
            w, h, _ = self.atlases.get(fm.WHEEL_BLUR)
            self.weights.setdefault(fm.WHEEL_BLUR, min(1.0, WHEEL_BLUR_TEXELS / max(w, h)))
            blur_slot = (w, h)
            if not self.wheel_ids:
                self.wheel_ids |= {id(section) for section in wheels[0]}
                work += [(section, set(wheels[1])) for section in wheels[0]]
        for family, rgb in self.filler.items():
            if family in self.families:
                fm.fill_transparent(self.atlases.get(family), rgb, below=PAINT_THROUGH_ALPHA)
        if self.native_optics and self.classifier is None and fm.LIGHTS in self.families:
            self._plan_native_optics(work)
        # Trims whose Forza technique scales its texels (trim_art, fm.with_scale) sample
        # the scaled atlas, a family of its own.
        for section, section_lods in work:
            for sub in section.subsections:
                if sub.lod in section_lods:
                    family = self._resolve(section, sub).family
                    if family and family not in self.families and fm.base_family(family) in self.families:
                        self.families = tuple(self.families) + (family,)
                        self.weights.setdefault(family, self.weights.get(fm.base_family(family), 1.0))
        fam_chunks: dict[str, list] = {f: [] for f in self.families}
        swatches: list[fm.SubMaterial] = []
        art_subs = {}  # id(sub) -> (section, sub, SubMaterial): trim artwork and detail (trim_art)
        detail_ids = set()  # id(sub) of the detail ones
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        native_art = frozenset()
        if self.native_decals:
            from dsfforza.convert import decals, fh4_ext_badges

            # Both FH4 badge passes sample the dedicated ext_badges DDS.
            native_art = decals.CUTOUT | decals.WHEEL | {fh4_ext_badges.CUTOUT, fh4_ext_badges.OPAQUE}

        for section, section_lods in work:
            not_cabin = not CABIN_SECTIONS.fullmatch(section.name)
            for sub in section.subsections:
                if sub.lod not in section_lods:
                    continue
                # Resolved once (_bake_lenses resolves first: is_lens reads the unbaked lens).
                sid = id(sub)
                m = self.resolved.get((id(section), sid)) or self._resolve(section, sub)
                self.resolved[(id(section), sid)] = m
                if native_art and sub.material.lower() in native_art:
                    continue
                alpha_tested = m.technique in fm.ALPHA_TESTED
                if self._uses_atlas(m) and m.kind == "textured":
                    technique = fm.technique_scale(m.technique)[0]
                    if technique in ART_TECHNIQUES or technique in DETAIL_TECHNIQUES:
                        art_subs[sid] = (section, sub, m)
                    if technique in DETAIL_TECHNIQUES:
                        detail_ids.add(sid)
                    pool = section.vertices_for(sub)
                    t_arr = sub_tri_array(sub)
                    if not len(t_arr):
                        self.cutout.add(sid)
                        continue
                    pos_arr, _, uv0_arr, *_ = pool_arrays(pool)
                    if isinstance(m, TileWrapped):
                        sub_tris = sub.triangles()
                        sub_uvs = [m.triangle([pool[i].uv0 for i in tri]) for tri in sub_tris]
                        uv_out = np.asarray(sub_uvs, dtype=np.float64).reshape(-1, 3, 2)
                        cut = fm.triangles_alpha_cut(self.atlases.get(m.family), sub_uvs) if alpha_tested else None
                    else:
                        uv_out = m.uv_array(uv0_arr)[t_arr]
                        cut = fm.triangles_alpha_cut(self.atlases.get(m.family), uv_out) if alpha_tested else None
                    p_t = pos_arr[t_arr]
                    e1 = p_t[:, 1] - p_t[:, 0]
                    e2 = p_t[:, 2] - p_t[:, 0]
                    cx = e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1]
                    cy = e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2]
                    cz = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
                    areas = 0.5 * np.sqrt(cx * cx + cy * cy + cz * cz)
                    n_t = len(t_arr)
                    if alpha_tested and any(cut):
                        cut_arr = np.asarray(cut, dtype=bool)
                        for k in np.flatnonzero(cut_arr).tolist():
                            self.dropped.add((sid, k))
                        keep_idx = np.flatnonzero(~cut_arr)
                        if not len(keep_idx):
                            self.cutout.add(sid)
                            continue
                        uv_out = uv_out[keep_idx]
                        areas = areas[keep_idx]
                        ks = keep_idx.astype(np.int64)
                    else:
                        ks = np.arange(n_t, dtype=np.int64)
                    fam_chunks[m.family].append((sid, uv_out, ks, sub.lod, areas, not_cabin, alpha_tested))
                    self.atlas_subs.add(sid)
                elif self._uses_atlas(m) and m.kind == "swatch":
                    swatches.append((sub, m))
        fam_data = self._pack_fam_chunks(fam_chunks)
        art_sids = {sid for f in self.families for sid, _, _ in fam_data[f][6] if sid in art_subs}
        self._has_art = bool(art_sids)
        # The artwork budget below is judged without the density floors (_floors): raised,
        # an engine picture that is itself artwork would push the rest of the car's
        # artwork flat (JAG_XJ220_93: 21 subsections).
        self.use_floors = not art_sids
        region_cache: dict[tuple[str, frozenset[int]], tuple[list, np.ndarray]] = {}
        self._layout_arrays(
            fam_data,
            swatches,
            extra_solids,
            region_cache=region_cache,
            excluded=frozenset(),
            pack=pack or bool(art_sids),
            build_sub_owners=not art_sids,
        )
        chosen: set[int] = set()
        if art_sids:
            # Trim artwork and detail (trim_art) may not cost the rest of the car much
            # resolution: past ART_MIN_SCALE_SHARE the detail subsections take one flat
            # colour each, then the artwork's too.
            with_all = self.pack_scale
            flat = {sid: self._art_swatch(*art_subs[sid]) for sid in art_sids}

            def layout(flat_ids, *, final: bool = False):
                excl = frozenset(flat_ids)
                self._layout_arrays(
                    fam_data,
                    # In art_subs' (the carbin's) order, not flat_ids': a set of id()s, whose order
                    # changes from run to run and would move the swatch cells with it.
                    swatches + [(art_subs[sid][1], flat[sid]) for sid in art_subs if sid in excl],
                    extra_solids,
                    region_cache=region_cache,
                    excluded=excl,
                    build_sub_owners=final,
                )
                return self.pack_scale

            base = layout(set(flat))
            details = set(flat) & detail_ids
            if with_all >= ART_MIN_SCALE_SHARE * base:
                chosen = set()
            elif details and layout(details) >= ART_MIN_SCALE_SHARE * base:
                chosen = details
            else:
                chosen = set(flat)
            self.use_floors = True
            layout(chosen, final=True)
            for sid in chosen:
                section, sub = art_subs[sid][:2]
                self.resolved[(id(section), id(sub))] = flat[sid]
                self.atlas_subs.discard(sid)
            self.art_flat = chosen
        for section, _ in work:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is not None:
                    self.planned[id(sub)] = (sub, m)
        self._plan_gloss(work)
        if wheel_blur and self.wheel_ids and self.wheel_texture():
            self._plan_wheel_rims(work)
        if blur_slot is not None:
            ramp = self._wheel_blur_ramp(shared_rim or wheels[0], set(wheels[1]), *blur_slot)
            if ramp is not None:
                self.atlases.get(fm.WHEEL_BLUR)[2][:] = ramp[0]
                self.wheel_blur_tint, self.wheel_blur_params = ramp[1], ramp[2]
        return self

    def add_extra_solids(self, extra: dict) -> bool:
        """Add extra solid swatch cells and re-pack in place (exact same result as re-running
        plan() with merged extra_solids when no trim-art budget decision was involved)."""
        if not extra:
            return True
        if getattr(self, "_has_art", False):
            return False
        for key, colour in extra.items():
            self.solid_colours[key] = tuple(colour)
        self.solids = {}
        self._pack()
        return True

    @staticmethod
    def _remap_tri_evaluator(fn, keep: np.ndarray):
        """Wrap a per-triangle evaluator `fn(k, wts)` / `fn.batch(ks, wts)` so local
        triangle indices map through `keep` after backface culling."""
        if fn is None:
            return None
        batch_fn = getattr(fn, "batch", None)

        def wrapped(k, wts):
            return fn(int(keep[k]), wts)

        if batch_fn is not None:

            def wrapped_batch(ks, wts):
                return batch_fn(keep[ks], wts)

            wrapped.batch = wrapped_batch
        return wrapped

    @staticmethod
    def _filter_front_facing(raw_items, *, front_facing: bool):
        cull_front = False
        if front_facing:
            for pos, _, _ in raw_items:
                fn_x = (pos[:, 1, 1] - pos[:, 0, 1]) * (pos[:, 2, 2] - pos[:, 0, 2]) - (pos[:, 1, 2] - pos[:, 0, 2]) * (
                    pos[:, 2, 1] - pos[:, 0, 1]
                )
                if (fn_x < 0.0).any():
                    cull_front = True
                    break
        tri_chunks, sub_spans = [], []
        total = 0
        for pos, fn, gfn in raw_items:
            if cull_front:
                fn_x = (pos[:, 1, 1] - pos[:, 0, 1]) * (pos[:, 2, 2] - pos[:, 0, 2]) - (pos[:, 1, 2] - pos[:, 0, 2]) * (
                    pos[:, 2, 1] - pos[:, 0, 1]
                )
                keep = np.flatnonzero(fn_x < 0.0)
                if not len(keep):
                    continue
                pos = pos[keep]
                fn = Texturing._remap_tri_evaluator(fn, keep)
                gfn = Texturing._remap_tri_evaluator(gfn, keep)
            tri_chunks.append(pos)
            start_tri = total
            total += len(pos)
            sub_spans.append((start_tri, total, fn, gfn))
        return tri_chunks, sub_spans, total

    def _has(self, family: str) -> bool:
        try:
            fm.texture_path(self.car_dir, family, self.lod0)
        except (FileNotFoundError, OSError):
            return False
        return True

    def summary(self) -> str:
        parts = []
        for family in self.families:
            raised = [r.scale for n, r in enumerate(self.regions[family]) if r.scale > self.scale[family] + 1e-9]
            parts.append(
                f"{family}: {len(self.regions[family])} regions at {self.scale[family]:.3f}x"
                + (f" ({len(raised)} raised to {', '.join(f'{s:.3f}x' for s in raised)})" if raised else "")
            )
        if self.wheel_blur_tint is not None:
            parts.append("wheel blur tint " + "/".join(f"{c:.2f}" for c in self.wheel_blur_tint))
        paint = {t: k for t, k in self.wheel_paint.items() if k != 1.0}
        if paint:
            parts.append("rim PaintScale " + ", ".join(f"{t} {round(k, 3):g}" for t, k in sorted(paint.items())))
        return f"atlas {self.size[0]}x{self.size[1]}, " + ", ".join(parts) + f", {len(self.solids)} solid cells"
