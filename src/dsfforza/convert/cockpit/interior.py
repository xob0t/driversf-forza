"""The interior entry (N+1000) built from the Forza cockpit: materials, needles and
convert_interior."""

from __future__ import annotations

import functools
import struct
from dataclasses import dataclass, field

from dsfforza.convert import forza_materials as fm
from dsfforza.convert import glass
from dsfforza.convert.cockpit.body_art import plan_cockpit_decals, split_tri_mask
from dsfforza.convert.cockpit.geometry import (
    DIGITAL_TECHNIQUES,
    DISPLAY_COLOUR,
    FLAT_DEFAULT,
    FORCE_FLAT,
    GAUGE_IDS,
    INTERIOR_MASK,
    INTERIOR_MIRROR,
    INTERIOR_PAINT,
    LIGHT_SECTIONS,
    SHELL_SKIP,
    SKIP_SECTIONS,
    CockpitFit,
    PopupPanel,
    _add,
    derived_flat_colour,
    flat_colour,
    parked_needle,
    parse_shader_colours,
    promote_lod,
    rotate_about,
)
from dsfforza.convert.cockpit.visibility import (
    POPUP_CULL_FRACS,
    cull_offsets,
    cull_sections,
    decimate_section,
    popup_forza_matrix,
    shell_closes,
    transform_section_lod0,
    visible_triangles_animated,
)
from dsfforza.formats import carbin
from dsfforza.formats.vehicle_spool import STATIC_READ_BUFFER, read_size

# --- the interior entry ---------------------------------------------------------------


@dataclass
class InteriorMaterials:
    textured: bytes  # local "Interior" material (samples the interior TEXC)
    needles: bytes | None  # local "Dials" material, stride 20, opaque (GPCH 151)
    texture: bytes  # interior TEXC UID
    shared: dict  # role -> material UID (paint, glass, trim)
    layout: dict  # material -> (stride, MODL flag), from the host
    needle_part: int | None
    cabin_part: int


def local_material_kind(info: dict) -> str | None:
    """'dials' or 'interior' for an interior MACO (dsf_materials.material_info), by its
    MATX name or alpha test, else None."""
    base = info["path"].lower().replace("\\", "/").rsplit("/", 1)[-1]
    if "_dials" in base or "g_hAlphaTestRefValue" in info["params"]:
        return "dials"
    return "interior" if "_interior" in base else None


def host_interior(stream, interior, known: dict | None = None) -> InteriorMaterials:
    """Read the host interior's materials, strides and MODL flags. known: the
    conversion's material layouts (forza2dsf.Builder.layout; default
    forza2dsf.MATERIAL_LAYOUT), for shared materials the interior doesn't use."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf
    from dsfforza.formats.vehicle_mesh import child

    drsp = child(child(interior, "MDXN"), "DRSP")
    local, texc = {}, {}
    for e in drsp.children:
        if e.tag == "MACO":
            info = dm.material_info(stream, e)
            kind = local_material_kind(info)
            if kind and kind not in local:
                local[kind] = info
        elif e.tag == "TEXC":
            texc[dm.current(stream, child(e, "UIDC"))[:8]] = e
    if "interior" not in local:
        raise ValueError("host interior has no _Interior material")
    # Strides and flags per material, and which part holds the needles.
    subs, strides = {}, {}
    for e in drsp.children:
        if e.tag == "SBMC":
            d = dm.current(stream, child(e, "SBBH"))
            subs[d[:8]] = (d[8:16], d[16:24], struct.unpack_from("<I", d, 0x3C)[0])
        elif e.tag == "VXCK":
            d = dm.current(stream, child(e, "VXHD"))
            strides[d[:8]] = struct.unpack_from("<I", d, 12)[0]
    modl = dm.current(stream, child(child(interior, "NONR"), "MODL"))
    parts = struct.unpack_from("<I", modl)[0]
    layout, sizes, needle_part, cabin_part = {}, {}, None, 0
    for p in range(parts):
        count, offset = struct.unpack_from("<II", modl, 0x10 + p * 0x60 + 0x48)
        for k in range(count):
            _mask, n, uid_off, extra_off = struct.unpack_from("<4I", modl, offset + k * 16)
            for i in range(n):
                uid = modl[uid_off + i * 8 : uid_off + i * 8 + 8]
                flag = struct.unpack_from("<I", modl, extra_off + i * 4)[0]
                mat, vb, indices = subs[uid]
                layout.setdefault(mat, (strides[vb], flag))
                sizes[mat] = sizes.get(mat, 0) + indices
                if local.get("dials") and mat == local["dials"]["uid"]:
                    needle_part = p
    shared_used = [m for m in layout if m not in {i["uid"] for i in local.values()}]

    def pick(stride: int, flag: int | None, fallback: bytes) -> bytes:
        found = [m for m in shared_used if layout[m][0] == stride and (flag is None or layout[m][1] == flag)]
        return max(found, key=lambda m: sizes[m]) if found else fallback

    glass = pick(28, 7, forza2dsf.GLASS)
    # 145/147 vanilla kind-1 interiors paint with INTERIOR_PAINT (GLOBAL_Chassis_LOD1;
    # the other 2, Fire_Truck and VW_Camper_1965, have no exterior paint in kind 1).
    # Picking the largest stride-32 material instead took GLOBAL_LOD_Chrome on hosts
    # that use more chrome than paint (193, the Mustang's host).
    paint = INTERIOR_PAINT if INTERIOR_PAINT in shared_used else pick(32, 5, forza2dsf.PAINT)
    # Without the engine trim the largest stride-28 material can be a chassis
    # one (193: Chassis_LOD1); keep the engine trim, MATERIAL_LAYOUT has its layout.
    trim = forza2dsf.TRIM
    # 147/147 vanilla interiors use INTERIOR_MIRROR (GLOBAL_Chassis_Chrome, dynamic cubemap)
    # on mirror glass; 99/147 also use forza2dsf.CHROME (GLOBAL_LOD_Chrome, static cubemap)
    # on chrome trim. Both share stride 32 / MODL flag 5 and CHROME_UV.
    chrome = INTERIOR_MIRROR
    for uid in (glass, paint, trim, chrome, forza2dsf.CHROME):
        layout.setdefault(uid, (forza2dsf.MATERIAL_LAYOUT if known is None else known).get(uid, (28, 5)))
    tex = next(iter(local["interior"]["textures"]))
    if tex not in texc:
        raise ValueError(f"interior texture {tex.hex()} is not in the interior entry")
    return InteriorMaterials(
        local["interior"]["uid"],
        local["dials"]["uid"] if "dials" in local else None,
        tex,
        {"paint": paint, "glass": glass, "trim": trim, "chrome": chrome, "tyre": None, "skip": None},
        layout,
        needle_part,
        cabin_part,
    )


def _needle_vertex(pos, uv, gauge_id: int, normal, stride: int = 20, comp: int = 0) -> bytes:
    """Host needle layout: s0 4 x i16, s8 4 x f16 (u, v, gauge id, comp), then at
    stride 20 s5 4 x u8 (the normal). Hosts 250 and 293 draw their Dials
    material from a stride-16 buffer without the normal (145 vanilla interiors
    use 20)."""
    from dsfforza.convert import forza2dsf

    q = [max(-32768, min(32767, round(c * forza2dsf.POSITION_SCALE))) for c in pos]
    head = struct.pack("<4h4e", q[0], q[1], q[2], 4096, uv[0], uv[1], float(gauge_id), float(comp))
    if stride == 16:
        return head
    p0, p1 = forza2dsf.spherical(normal)
    return head + struct.pack("<4B", p0, p1, 128, 128)


# Vertex-cluster cells (m) tried in turn until the interior MDXN and VEHC read size fit.
DECIMATE_LADDER = (0.0, 0.004, 0.007, 0.01, 0.015, 0.02, 0.03)
# Largest vanilla interior MDXN (Sports Coupe 10); port_car enforces the same unless --mdxn-limit raises it.
INTERIOR_MDXN_LIMIT = 0x12D000


def vehc_read_size(vehc) -> int:
    """Spool read size Driver.exe FUN_008FB720 computes for a VEHC entry
    (research/spool-limits.md, 'Shared spool read buffer'):
    align(align(total + align4(name_len), 1 << align_log2), 0x800)."""
    from dsfforza.formats.chnk import layout

    return read_size(vehc, layout(vehc.children)[0])


def _interior_over(mdxn_size: int, read_size: int, opts: CockpitOptions) -> list[str]:
    """Size checks for one convert_interior ladder attempt: MDXN against opts.mdxn_limit
    and the kind-1 VEHC spool read size against opts.read_limit (port_car.check_entry)."""
    over = []
    if mdxn_size > opts.mdxn_limit:
        over.append(f"MDXN {mdxn_size:#x} > {opts.mdxn_limit:#x}")
    if opts.read_limit is not None and read_size > opts.read_limit:
        over.append(f"VEHC read {read_size:#x} > {opts.read_limit:#x}")
    return over


@dataclass
class CockpitOptions:
    # Forza's <_cockpit.carbin> (LOD 0) pairs with the exterior carbin's finest body
    # (<_lod0.carbin> / main carbin LOD 1), never far-distance LOD 5 (~500 tris whose
    # chords slice across gauges, fenders, pillars, and windscreens on 437/697 cars, #1035).
    # Visibility-culling the LOD-1 shell against the cockpit drops ~88% of unseen shell
    # triangles (median 16,660 -> 2,067 tris across 697 non-stub cars).
    shell_lod: int = 1  # main-carbin LOD for the outer body seen through the windows
    shell: bool = True
    # TODO(fit, #507): headlights, atlas_format and atlas_weights remain budget choices.
    # Xbox audit (2026-12-16): 147/703 carry headlight* sections (all FH1), 28 with
    # visible non-glass triangles. Fixed lamps still default off to save lights_LOD0
    # space. Animated pop-ups are handled separately and FH4 enables headlights.
    headlights: bool = False  # the cockpit carbin's headlight sections (lights_LOD0)
    atlas_size: tuple[int, int] | None = None
    # DXT1 halves the atlas (175 KiB vs 349 KiB for 512^2 w/ mips toward INTERIOR_MDXN_LIMIT).
    # Confirmed-static: 147/147 vanilla _Interior textures are 512^2 DXT5 (the 9 kind-1 DXT1
    # textures are small digital-dial textures), and GPCH 169 pass 0 PS multiplies specular
    # intensity (0.03, power 24) by diffuse alpha (r2.w), so DXT1 forces full 0.03 specular.
    atlas_format: str = "DXT1"
    # interior_LOD0 holds the whole cabin (trims, dials, labels); nodamage_LOD0
    # only the outside parts seen through the windows (A-pillars, mirrors,
    # bonnet), so the cabin gets four times the texel density.
    atlas_weights: dict = field(default_factory=lambda: {fm.NODAMAGE: 1.0, fm.LIGHTS: 1.0, fm.INTERIOR: 4.0})
    # nodamage_LOD0 holds, in the cockpit atlas, just the outside parts seen through
    # the windows (A-pillars, mirrors, bonnet, glazing; fm.is_cockpit_exterior), the
    # same texels the exterior draws them with: they are converted as the exterior
    # converts them (dsf_materials.Texturing's defaults: no lift, tone or filler, the
    # exterior's plain texel for paint-through). Cabin trims come from interior_LOD0
    # in their own colours (research/cockpit.md, "Cabin trims sample interior_LOD0").
    decimate: float = 0.0  # fixed vertex-cluster cell (m); 0 = step through DECIMATE_LADDER
    cull: bool = True  # drop triangles never seen from the head
    cull_resolution: int = 256  # cube-map face size for the visibility pass
    mdxn_limit: int = INTERIOR_MDXN_LIMIT
    read_limit: int | None = STATIC_READ_BUFFER


class CockpitBinding:
    """dsf_materials.Binding-like object for add_geometry: textured cockpit
    subsections use the interior's own material through the cockpit atlas,
    the rest the host interior's paint/glass/trim. Paint samples the shared
    paint atlas at paint_uv (the converted exterior's paint texel). Mirror glass
    uses GLOBAL_Chassis_Chrome (shared["chrome"], dynamic cubemap, 147/147 vanilla
    interiors). On the outside parts (`outside(section)`) and tiling cabin chrome,
    chrome takes GLOBAL_LOD_Chrome (forza2dsf.CHROME, 99/147 vanilla interiors),
    and the atlas trims Texturing gave a gloss material take its copy of the
    Lights material (`gloss`: Texturing kind -> UID), as on the exterior."""

    def __init__(
        self,
        texturing,
        materials: InteriorMaterials,
        paint_uv,
        gloss: dict | None = None,
        outside=None,
        flat_map: dict[tuple, tuple[int, int, int, int]] | None = None,
        shell_ids: set[int] | None = None,
        decal_plan=None,
        decal_materials: dict[str, bytes] | None = None,
    ):
        self.texturing, self.materials, self._paint_uv = texturing, materials, paint_uv
        self.gloss = gloss or {}
        self.outside = outside or (lambda _section: False)
        self.flat_map = flat_map or {}
        self.shell_ids = shell_ids if shell_ids is not None else set()
        self.decal_plan = decal_plan
        self.decal_materials = decal_materials or {}
        self.decals = decal_plan.routes if decal_plan is not None else {}

    def _is_shell_flat(self, section, sub) -> bool:
        """True for main-carbin outer-shell subsections drawn flat via `flat_map`:
        never route them through `self.texturing.material()`, whose `_art_swatch()`
        samples cockpit `nodamage_LOD0.xds` instead of main-carbin `nodamage.xds`."""
        if id(section) not in self.shell_ids or sub.material.lower().startswith("mirror"):
            return False
        if self.decal_plan is not None and (id(sub) in self.decals or id(sub) in self.decal_plan.empty_subs):
            return False  # Stock RGB trims have their own main-carbin sheet.
        return fm.classify(sub.material)[0] not in (fm.PAINT, fm.GLASS, fm.SKIP, fm.CHROME)

    def _flat(self, section, sub) -> bool:
        """Borrowed main-carbin sections (`section.flat`, a steering wheel
        added to a cockpit that has none) whose UVs don't fit the atlases:
        everything but paint and glass is drawn flat."""
        return getattr(section, "flat", False) and self.texturing.material(section, sub) not in (fm.PAINT, fm.GLASS)

    def _flat_colour(self, section, sub) -> tuple[int, int, int, int]:
        return self.flat_map.get((section.name, sub.lod, sub.material, sub.uv_transform)) or flat_colour(sub.material)

    def _is_outside(self, section) -> bool:
        return id(section) in self.shell_ids or self.outside(section)

    def material(self, section, sub, shared):
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza2dsf

        if sub.material.lower() in DIGITAL_TECHNIQUES:
            return self.materials.textured
        if sub.material.lower().startswith("mirror") and shared.get("chrome"):
            return shared["chrome"]  # GLOBAL_Chassis_Chrome (147/147 vanilla interiors' mirror glass)
        if self._is_shell_flat(section, sub) or FORCE_FLAT.match(sub.material) or self._flat(section, sub):
            return self.materials.textured
        if self.decal_plan is not None:
            sid = id(sub)
            if sid in self.decal_plan.empty_subs:
                return None
            if (info := self.decal_plan.sub_info.get(sid)) is not None:
                return self.decal_materials[info[0]]
        kind = self.texturing.material(section, sub)
        if (
            kind != fm.SKIP
            and shared.get("chrome")
            and self._is_outside(section)
            and fm.classify(sub.material)[0] == fm.CHROME
        ):
            return forza2dsf.CHROME  # GLOBAL_LOD_Chrome at CHROME_UV (#232)
        if (
            kind == fm.TRIM
            and shared.get("chrome")
            and not self._is_outside(section)
            and fm.classify(sub.material)[0] == fm.CHROME
        ):
            return forza2dsf.CHROME  # tiling cockpit_chrome (ps 0xaa82c has no base texture)
        if kind in self.gloss:
            return self.gloss[kind]
        if dm.is_atlas_kind(kind) or kind == fm.TRIM:
            return self.materials.textured
        return shared.get(kind)

    def _split_route(self, sub):
        """Return `Route` for an opaque (`clip < 0`) body-artwork route whose triangles
        split between `FORZA_Decal_LOD1` (`selected`) and `INTERIOR_PAINT` (`~selected`)."""
        if self.decal_plan is None:
            return None
        sid = id(sub)
        route = self.decals.get(sid)
        if route is None or route.selected.all():
            return None
        info = self.decal_plan.sub_info.get(sid)
        if info is None or self.decal_plan.materials[info[0]][1].clip >= 0:
            return None
        return route

    def sub_tri_materials(self, _section, sub, material: bytes, _lamps, ks=None) -> dict[bytes, object] | None:
        route = self._split_route(sub)
        if route is None:
            return None
        paint = self.materials.shared.get("paint") if self.materials is not None else None
        if paint is None or paint == material:
            return None
        return split_tri_mask(route.selected, ks, material, paint)

    def sub_uv_fn(self, section, sub):
        if sub.material.lower() in DIGITAL_TECHNIQUES:
            key = ("display",) + DISPLAY_COLOUR
            suv = self.texturing.solid_uv(key)
            return lambda _k, raw, _suv=suv, _key=key: ([_suv] * len(raw), _key)
        if self._is_shell_flat(section, sub) or FORCE_FLAT.match(sub.material) or self._flat(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            suv = self.texturing.solid_uv(key)
            return lambda _k, raw, _suv=suv, _key=key: ([_suv] * len(raw), _key)
        if self.decal_plan is not None and (info := self.decal_plan.sub_info.get(id(sub))) is not None:
            lay = self.decal_plan.layout_for(info)
            xf = sub.uv_transform
            if (route := self._split_route(sub)) is not None:
                sel, puv = route.selected, self._paint_uv
                return lambda k, raw, _lay=lay, _xf=xf, _sel=sel, _puv=puv: (
                    _lay.map_single(raw, _xf) if _sel[k] else ([_puv] * len(raw), None)
                )
            return lambda _k, raw, _lay=lay, _xf=xf: _lay.map_single(raw, _xf)
        if self.texturing.material(section, sub) == fm.TRIM and not self._chrome(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            suv = self.texturing.solid_uv(key)
            return lambda _k, raw, _suv=suv, _key=key: ([_suv] * len(raw), _key)
        return self.texturing.sub_uv_fn(section, sub)

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        if sub.material.lower() in DIGITAL_TECHNIQUES:
            key = ("display",) + DISPLAY_COLOUR
            return None, self.texturing.solid_uv(key), None, (key,)
        if self._is_shell_flat(section, sub) or FORCE_FLAT.match(sub.material) or self._flat(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            return None, self.texturing.solid_uv(key), None, (key,)
        if self.decal_plan is not None and (info := self.decal_plan.sub_info.get(id(sub))) is not None:
            if (route := self._split_route(sub)) is not None and len(k_arr) and not route.selected[k_arr[0]]:
                return None, self._paint_uv, None, (None,)
            return self.decal_plan.layout_for(info).map_batch(raw_uv0, sub.uv_transform)
        if self.texturing.material(section, sub) == fm.TRIM and not self._chrome(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            return None, self.texturing.solid_uv(key), None, (key,)
        return self.texturing.sub_uv_batch(section, sub, k_arr, raw_uv0)

    def triangle_uvs(self, section, sub, triangle_index, raw_uvs):
        if sub.material.lower() in DIGITAL_TECHNIQUES:
            key = ("display",) + DISPLAY_COLOUR
            return [self.texturing.solid_uv(key)] * len(raw_uvs), key
        if self._is_shell_flat(section, sub) or FORCE_FLAT.match(sub.material) or self._flat(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            return [self.texturing.solid_uv(key)] * len(raw_uvs), key
        if self.decal_plan is not None and (info := self.decal_plan.sub_info.get(id(sub))) is not None:
            if (route := self._split_route(sub)) is not None and not route.selected[triangle_index]:
                return [self._paint_uv] * len(raw_uvs), None
            return self.decal_plan.layout_for(info).map_single(raw_uvs, sub.uv_transform)
        if self.texturing.material(section, sub) == fm.TRIM and not self._chrome(section, sub):
            key = ("flat",) + self._flat_colour(section, sub)
            return [self.texturing.solid_uv(key)] * len(raw_uvs), key
        return self.texturing.triangle_uvs(section, sub, triangle_index, raw_uvs)

    def _chrome(self, section, sub) -> bool:
        if sub.material.lower().startswith("mirror"):
            return True
        if fm.classify(sub.material)[0] != fm.CHROME:
            return False
        return self._is_outside(section) or self.texturing.material(section, sub) == fm.TRIM

    @property
    def paint_uv(self):
        return self._paint_uv


@functools.lru_cache(maxsize=1)
def _pwl_linear_lut():
    import numpy as np

    from dsfforza.convert import lamp_shaders

    return np.array([lamp_shaders._pwl_gamma_to_linear(i) for i in range(256)], dtype=np.float64)


def _load_wood_linear(car_folder) -> tuple[float, float, float] | None:
    """Mean linear RGB (0..1) of `<car_folder>/wood.xds` (CockpitWoodSampler) if present,
    else None. Applies Xbox 360 Xenos PWL gamma decode (`lamp_shaders._pwl_gamma_to_linear`)
    for each RGB channel whose XDS fetch constant sets `Sign{X,Y,Z} == 3` (`GPUSIGN_GAMMA`;
    `dword0 & 0xFF == 0xFE` on 144/144 FM4/FH1 `wood.xds` files), and linear `byte / 255`
    for non-PWL channels."""
    from pathlib import Path

    if car_folder is None or not Path(car_folder).is_dir():
        return None
    path = next((p for p in Path(car_folder).iterdir() if p.name.lower() == "wood.xds"), None)
    if path is None:
        return None
    import numpy as np

    from dsfforza.formats import xds

    data = path.read_bytes()
    blocks, w, h, fourcc = xds.untile(data)
    dword0 = struct.unpack_from(">I", data, 0x1C)[0]
    arr = np.frombuffer(xds.decode_rgba(blocks, w, h, fourcc), dtype=np.uint8).reshape(h, w, 4)
    pwl = _pwl_linear_lut()
    means = [
        float(pwl[arr[..., ch]].mean()) if ((dword0 >> (2 + 2 * ch)) & 3) == 3 else float(arr[..., ch].mean()) / 255.0
        for ch in range(3)
    ]
    return (means[0], means[1], means[2])


def _collect_flat_colours(
    sections,
    shell,
    chase_whole,
    *,
    shell_ids: set[int],
    used_shell_lods: set[int],
    outside,
    classifier,
    families: tuple[str, ...],
    atlases,
    car_settings: dict,
    car_colours: dict,
    wood_lin: tuple[float, float, float] | None,
) -> tuple[dict[tuple, tuple[int, int, int, int]], set[tuple[int, int, int, int]]]:
    """Precompute Forza-derived flat colours for every subsection that may draw flat
    (FORCE_FLAT, borrowed section.flat, tiling trims, or subsections outside the
    planned atlas families), keyed by (name, lod, material, uv_transform) so coarser
    shell LODs never alias finer LODs. Also collects every fallback colour
    `CockpitBinding._flat_colour` can return for subsections outside `flat_map` so
    `Texturing.solid_uv(("flat",) + colour)` can never raise KeyError."""
    flat_map: dict[tuple, tuple[int, int, int, int]] = {}
    fallback_colours: set[tuple[int, int, int, int]] = {FLAT_DEFAULT}
    shell_atlases = getattr(atlases, "_main", None) or atlases
    for s in (*sections, *shell, *chase_whole):
        is_shell = id(s) in shell_ids
        is_out = outside(s)
        sub_cls = fm.classify if is_shell else classifier
        want_lods = used_shell_lods if is_shell else {0}
        for sub in s.subsections:
            if sub.lod not in want_lods or not len(carbin.sub_tri_array(sub)):
                continue
            low = sub.material.lower()
            if low in DIGITAL_TECHNIQUES or low.startswith("mirror") or getattr(sub, "banner_sheet", None) is not None:
                continue
            key = (s.name, sub.lod, sub.material, sub.uv_transform)
            if key in flat_map:
                continue
            m = fm.resolve(s, sub, sub_cls)
            if m.role in (fm.PAINT, fm.GLASS, fm.SKIP) or (
                (is_out or m.kind == "tiling") and fm.classify(sub.material)[0] == fm.CHROME
            ):
                continue
            if (
                is_shell
                or FORCE_FLAT.match(sub.material)
                or getattr(s, "flat", False)
                or m.kind == "tiling"
                or m.role == fm.TRIM
                or m.family not in families
            ):
                flat_map[key] = derived_flat_colour(
                    s,
                    sub,
                    shell_atlases if is_shell else atlases,
                    car_settings,
                    car_colours,
                    outside=is_out,
                    classifier=sub_cls,
                    wood_lin=wood_lin,
                )
            else:
                fallback_colours.add(flat_colour(sub.material))
    return flat_map, fallback_colours


def _zero_sky_map(sections, lod: int) -> dict[int, object]:
    """Zero sky-visibility arrays per vertex pool for size-only ladder probes (sky only fills s0.w)."""
    import numpy as np

    out: dict[int, object] = {}
    for sec in sections:
        for sub in sec.subsections:
            if sub.lod != lod:
                continue
            pool = sec.vertices_for(sub)
            pid = id(pool)
            if pool and pid not in out:
                out[pid] = np.zeros(len(pool), dtype=np.float64)
    return out


def _needle_colour(atlases, section, sub) -> tuple[int, int, int, int]:
    m = fm.resolve(section, sub, fm.classify_cockpit)
    if m.family is None:
        raise ValueError(f"{section.name}.{sub.material}: needle technique has no texture family")
    r, g, b, _ = fm.footprint_colour(atlases.get(m.family), m.bounds)
    return (r, g, b, 255)


def _needle_mip(weighted, side):
    """Box-filter sums of (RGB * alpha, alpha), keeping precision down to alpha 1."""
    import numpy as np

    h, w = weighted.shape[:2]
    h, w = h // side, w // side
    sums = weighted.reshape(h, side, w, side, 4).sum(axis=(1, 3), dtype=np.uint32)
    mip = np.empty((h, w, 4), np.uint8)
    mip[..., 3] = (sums[..., 3] + side * side // 2) // (side * side)

    # A bilinear tap can reach the eight surrounding texels. Extend the
    # alpha-weighted colour into empty neighbours without adding coverage.
    padded = np.pad(sums, ((1, 1), (1, 1), (0, 0)))
    rows = padded[:-2] + padded[1:-1] + padded[2:]
    near = rows[:, :-2] + rows[:, 1:-1] + rows[:, 2:]
    np.copyto(sums, near, where=sums[..., 3:] == 0)

    # BC1 fits colour endpoints to *all* 16 texels, regardless of alpha.
    # Fill the rest of each touched block (including neighbour-only blocks)
    # with its weighted colour so transparent black cannot pull endpoints in.
    blocks = sums.reshape(h // 4, 4, w // 4, 4, 4)
    totals = blocks.sum(axis=(1, 3), keepdims=True, dtype=np.uint32)
    np.copyto(blocks, totals, where=blocks[..., 3:] == 0)
    weight = np.maximum(sums[..., 3:], 1)
    mip[..., :3] = (sums[..., :3] + weight // 2) // weight
    return mip


def _needle_atlas(images: dict, solids: dict, template: bytes) -> tuple[bytes, dict]:
    """One BC1 texture for the host's _Dials, including any analogue companion.
    Filter source RGBA independently of cabin trim. GPCH 151 reads only
    RGB, so store just the colour blocks after filtering (see #1203)."""
    import numpy as np

    from dsfforza.formats import dds

    # As for cockpit decals, use the converter's standard mip count. One
    # transparent bilinear neighbour at its last level, and a whole aligned
    # BC1 block per flat swatch even there (no shared colour endpoints).
    pad = 1 << (dds.DEFAULT_MIPS - 1)
    block = 4 * pad
    width = max(len(solids) * block, max(a.shape[1] for a in images.values()) + 2 * pad)
    height = block if solids else 0
    rects = {}
    for key, image in images.items():
        h, w = image.shape[:2]
        rects[key] = (pad, height + pad, w, h)
        height += -(-(h + 2 * pad) // block) * block
    width, height = 1 << (width - 1).bit_length(), 1 << (height - 1).bit_length()
    pixels = np.zeros((height, width, 4), np.uint8)
    for key, (x, y, w, h) in rects.items():
        pixels[y : y + h, x : x + w] = images[key]
    for i, key in enumerate(solids):
        rects[key] = (i * block + block // 2, block // 2, 0, 0)
    uvs = {key: (x / width, y / height, w / width, h / height) for key, (x, y, w, h) in rects.items()}

    weighted = pixels.astype(np.uint32)
    weighted[..., :3] *= weighted[..., 3:]
    data = bytearray(dds.dds_header(width, height, dds.DEFAULT_MIPS, template, fourcc=b"DXT1"))
    for level in range(dds.DEFAULT_MIPS):
        mip = _needle_mip(weighted, 1 << level)
        # Add flat cells last so the RGB extension never picks up their colour.
        side = block >> level
        for i, colour in enumerate(solids.values()):
            mip[:side, i * side : (i + 1) * side] = colour
        data.extend(dds.encode_dxt1(mip.tobytes(), width >> level, height >> level))
    return bytes(data), uvs


def _prepare_needles(stream, children, texc, host_dds, mats, builder, animated, atlases):
    """Reserve the texture before the size probes and reuse it across ladder attempts."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child

    images, solids = {}, {}
    for g in animated.values():
        for sub in g.rest.subsections:
            if getattr(sub, "needle_image", None) is not None:
                images[id(sub)] = sub.needle_image
            else:
                solids[id(sub)] = _needle_colour(atlases, g.rest, sub)
    if not images:
        return {("needle",) + c: c for c in solids.values()}, {}
    data, uvs = _needle_atlas(images, solids, host_dds)
    uid = builder.new_uid()
    index = next(
        i
        for i, e in enumerate(children)
        if e.tag == "MACO" and dm.current(stream, child(e, "MAHE"))[:8] == mats.needles
    )
    children[index] = dm.retarget_material(stream, children[index], {mats.texture: uid})
    children.append(dm.texture_entry(texc, data, uid))
    return {}, uvs


def _needle_mesh(family, g, cal, place, stride, texturing, atlases, needle_uvs):
    """Keep semantic 8's gauge ID independent of the per-vertex texture coordinates."""
    verts, tris, remap = [], [], {}
    pool = g.rest.lod0_vertices
    # The engine draws the rest pose at 0 rpm / 0 mph: turn the min pose there.
    turn = cal.rest_deg if cal is not None else 0.0
    for sub in g.rest.subsections:
        if needle_uvs:
            u, v0, du, dv = needle_uvs[id(sub)]
            uv = (u, v0)
        else:
            uv = texturing.solid_uv(("needle",) + _needle_colour(atlases, g.rest, sub))
        for tri in sub.triangles():
            out = []
            for i in tri:
                if needle_uvs and du:
                    uv = (u + du * pool[i].uv0[0], v0 + dv * pool[i].uv0[1])
                if (i, uv) not in remap:
                    remap[(i, uv)] = len(verts)
                    v = pool[i]
                    pos, nrm = v.position, v.normal
                    if turn:
                        pos = rotate_about(pos, g.pivot, g.normal, turn)
                        nrm = rotate_about(nrm, (0.0, 0.0, 0.0), g.normal, turn)
                    verts.append(_needle_vertex(place.point(pos), uv, GAUGE_IDS[family], place.normal(nrm), stride))
                out.append(remap[(i, uv)])
            tris.append(tuple(out))
    return verts, tris


def _restore_unrendered_displays(static: dict, replaced_displays: dict | None, needles) -> dict:
    """When the host interior has no needle material (`needles is None`), kind 1 does not
    draw `cf.digital_plan`, so restore any stripped display subsections into `static`."""
    import copy

    if needles is not None or not replaced_displays:
        return static
    out = dict(static)
    for name, subs in replaced_displays.items():
        if name not in out or not subs:
            continue
        sec = copy.copy(out[name])
        sec.subsections = [*sec.subsections, *subs]
        out[name] = sec
    return out


def _replaced_display_occluders(static: dict, replaced_displays: dict | None) -> list:
    """Shallow Section copies holding only the display subsections stripped for kind 1's
    `digital_plan`, so kind 2's chase sky-AO occludes rays through the display opening."""
    import copy

    if not replaced_displays:
        return []
    out = []
    for name, subs in replaced_displays.items():
        if name not in static or not subs:
            continue
        sec = copy.copy(static[name])
        sec.subsections = list(subs)
        out.append(sec)
    return out


def _load_popup_pivots(car) -> dict[str, tuple[float, float, float]]:
    """Map each Forza animated headlight section name to its GR2 bind pivot (Forza space),
    reading the cached animation files extracted by port_car.extract_animation."""
    import xml.etree.ElementTree as ET
    from pathlib import Path

    from dsfforza.convert import active_aero
    from dsfforza.formats import forza_animation

    folder = getattr(car, "folder", None)
    if folder is None:
        return {}
    adir = Path(folder) / "animation"
    members = ("carattribs.xml", "caranimationevents.xml", "car_skeleton_lod05.gr2", "car_animations_lod05.gr2")
    paths = [adir / m for m in members]
    if not all(p.is_file() for p in paths):
        return {}
    try:
        source = forza_animation.read(*(p.read_bytes() for p in paths))
    except (ET.ParseError, KeyError, ValueError, struct.error):
        return {}
    stage = active_aero.popup_stage(source)
    if stage is None:
        return {}
    model = source.models[stage.clip.root]
    draws = [d for d in forza_animation.draws(model, car.body) if not d.mesh.casefold().startswith("damage_")]
    if not draws:
        return {}
    owners: dict[str, int] = {}
    for draw in draws:
        prev = owners.setdefault(draw.mesh, draw.section_index)
        if prev != draw.section_index:
            return {}
    world = model.world()
    out: dict[str, tuple[float, float, float]] = {}
    for mesh, index in owners.items():
        path = model.meshes[mesh].split("|")
        pivot_bone = path[-2] if len(path) >= 2 else mesh
        pivot = (model.basis @ world[pivot_bone])[:3, 3]
        out[car.body[index].name] = (float(pivot[0]), float(pivot[1]), float(pivot[2]))
    return out


def _transform_section_lod(section: carbin.Section, matrix, *, lod: int = 0) -> carbin.Section:
    """Shallow copy of `section` with `lod` vertex positions and normals transformed by 4x4 `matrix`."""
    import copy

    if lod == 0:
        return transform_section_lod0(section, matrix)
    out = copy.copy(section)
    pool = section.lod_vertices
    if not pool:
        return out
    pos, nrm, uv0, uv1, ao = carbin.pool_arrays(pool)
    rot = matrix[:3, :3]
    trans = matrix[:3, 3]
    out.lod_vertices = carbin._VertexPool(None, ((pos @ rot.T) + trans, nrm @ rot.T, uv0, uv1, ao))
    return out


def _resolve_popup_panels(car, cf: CockpitFit, place, shell_names=frozenset()) -> dict[str, PopupPanel]:
    """Match UPVH POPUP_HEADLAMP panels (`cf.popup_panels`) to their cockpit carbin
    section names in `cf.static` (or shell-resident main-carbin names in `shell_names`).
    Prefers explicit `panel.section` bindings, then exact GR2 pivot matching from
    car.folder/animation (float32 hinge roundtrip < 1e-6 m), falling back to a strict
    1-to-1 LIGHT_SECTIONS vertex-proximity match only when no animation folder is present."""
    import math

    import numpy as np

    if not cf.popup_panels:
        return {}
    resolved: dict[str, PopupPanel] = {}
    pending: list[PopupPanel] = []
    for panel in cf.popup_panels:
        if panel.section is not None:
            if panel.section in cf.static or panel.section in shell_names:
                resolved[panel.section] = panel
        else:
            pending.append(panel)
    if not pending:
        return resolved
    gr2_pivots = _load_popup_pivots(car)
    if gr2_pivots:
        remaining = {n: piv for n, piv in gr2_pivots.items() if n not in resolved}
        for panel in pending:
            p_forza = place.forza(panel.pivot)
            best_name = min(remaining, key=lambda n: math.dist(p_forza, remaining[n]), default=None)
            if best_name is not None and math.dist(p_forza, remaining[best_name]) <= 1e-3:
                remaining.pop(best_name)
                if best_name in cf.static:
                    resolved[best_name] = panel
        return resolved
    candidates = [n for n in cf.static if LIGHT_SECTIONS.search(n) and n not in resolved]
    if len(candidates) != len(pending):
        return resolved
    cand_pts = {n: carbin.pool_arrays(cf.static[n].lod0_vertices)[0] for n in candidates if cf.static[n].lod0_vertices}
    pairs = []
    for pi, panel in enumerate(pending):
        p_forza = np.asarray(place.forza(panel.pivot), dtype=np.float64)
        for n, pts in cand_pts.items():
            pairs.append((float(np.linalg.norm(pts - p_forza, axis=1).min()), pi, n))
    used_p: set[int] = set()
    used_n: set[str] = set()
    for _, pi, n in sorted(pairs):
        if pi not in used_p and n not in used_n:
            used_p.add(pi)
            used_n.add(n)
            resolved[n] = pending[pi]
    return resolved


# Main-carbin (`lod0=False`) virtual families for shell artwork and FM4 0x4C53 pop-up swap sections pulled
# from <car>.carbin into kind 1: their UVs belong to nodamage.xds / Lights.xds, whose atlas
# packing differs from nodamage_LOD0.xds / lights_LOD0.xds (e.g. ACU_NSX_97, FER_355Berlinetta_94,
# POR_914_70). MAIN_NODAMAGE uses SCALED_SEP so fm.base_family(MAIN_NODAMAGE) == fm.NODAMAGE
# (paint-through and gloss), and MAIN_LIGHTS reuses fm.LIGHTS_RAW (PWL-to-sRGB LUT, disjoint
# from cockpit-carbin lights_LOD0).
MAIN_NODAMAGE = fm.COCKPIT_MAIN[fm.NODAMAGE]
MAIN_LIGHTS = fm.COCKPIT_MAIN[fm.LIGHTS]


class _CockpitAtlasCache(fm.AtlasCache):
    """AtlasCache serving LOD-0 atlases for cockpit-carbin sections and main-carbin
    (`lod0=False`) nodamage/Lights atlases for the shell and promoted pop-up sections."""

    def __init__(self, car_dir, *, lod0: bool = True, read_only: bool = True):
        super().__init__(car_dir, lod0=lod0, read_only=read_only)
        self._main = fm.AtlasCache(car_dir, lod0=False, read_only=read_only) if lod0 else None

    def get(self, family: str):
        if self._main is not None:
            if family == MAIN_NODAMAGE:
                return self._main.get(fm.NODAMAGE)
            if family == MAIN_LIGHTS:
                return self._main.get(fm.LIGHTS)
        return super().get(family)


def _resolve_popup_swap(car, cf: CockpitFit) -> tuple[tuple[str, ...], tuple[str, ...], list[carbin.Section]]:
    """Pair FM4 0x4C53 DOWN/UP section names and promote LOD-1 UP sections from raw
    `car.sections` for kind-1 cockpit rendering. Returns (down_names, up_names, up_sections)."""
    swap = cf.popup_swap
    if swap is None:
        return (), (), []
    if swap.down_sections and swap.up_sections:
        down_names, up_names = swap.down_sections, swap.up_sections
    else:
        from dsfforza.convert import active_aero

        down_names, up_names = active_aero.popup_swap_pairs(
            getattr(car, "sections", car.body), car.body, getattr(car, "folder", None)
        )
    if not down_names or not up_names:
        return (), (), []
    by_name = {s.name: s for s in getattr(car, "sections", car.body)}
    up_sections: list[carbin.Section] = []
    for name in up_names:
        if name in cf.static:
            continue
        sec = by_name.get(name)
        if sec is None:
            continue
        promoted = promote_lod(sec, 1) or promote_lod(sec)
        if promoted is not None:
            up_sections.append(promoted)
    return down_names, up_names, up_sections


def _cull_swap_up(
    swap_up_sections: list[carbin.Section],
    uncropped_sections: list[carbin.Section],
    shell: list[carbin.Section],
    shell_lod: int,
    swap_down_set: frozenset[str],
    eyes: list[tuple],
    resolution: int,
) -> list[carbin.Section]:
    """Visibility-cull FM4 0x4C53 UP sections against stationary cockpit + shell occluders
    with DOWN sections excluded, so raised pods are never occluded by stowed lids and never
    occlude stationary cockpit geometry at rest."""
    from dsfforza.convert.cockpit.visibility import visible_triangles

    if not swap_up_sections:
        return []
    shell_occ = [
        p
        for s in shell
        if s.name not in swap_down_set and (p := promote_lod(s, shell_lod) or promote_lod(s)) is not None
    ]
    occluders = [*uncropped_sections, *shell_occ]
    base = len(occluders)
    vis = visible_triangles([*occluders, *swap_up_sections], eyes, resolution)
    kept = {(si - base, ui): tris for (si, ui), tris in vis.items() if si >= base}
    culled = cull_sections(swap_up_sections, kept)
    return [s for s in culled if any(sub.lod == 0 and len(carbin.sub_tri_array(sub)) for sub in s.subsections)]


def _swap_classifier(base_classifier, swap_up_names: set[str], *, lod0_atlases: bool):
    """Wrap `base_classifier` so promoted main-carbin FM4 UP sections resolve with main
    exterior techniques and sample main-carbin (`lod0=False`) nodamage/Lights atlases."""
    if not swap_up_names:
        return base_classifier

    def classify_with_swap(name: str, section: str | None = None):
        if section in swap_up_names:
            role, family = fm.classify(name)
            if role == fm.TRIM and family is not None:
                role = fm.TEXTURED
            if lod0_atlases:
                family = fm.COCKPIT_MAIN.get(family, family)
            return role, family
        if getattr(base_classifier, "section_aware", False):
            return base_classifier(name, section)
        return base_classifier(name)

    classify_with_swap.section_aware = True
    return classify_with_swap


def _sections_need_family(sections, target_names: set[str], classifier, family: str) -> bool:
    """True when any kept section in `target_names` packs a textured/swatch subsection on `family`."""
    for s in sections:
        if s.name not in target_names:
            continue
        for sub in s.subsections:
            if sub.lod != 0 or not sub.triangles() or FORCE_FLAT.match(sub.material):
                continue
            m = fm.resolve(s, sub, classifier)
            if m.role == fm.TEXTURED and m.family == family and m.kind in ("textured", "swatch"):
                return True
    return False


def _sections_need_lights(sections, popup_names: set[str], classifier) -> bool:
    """True when any kept animated pop-up section draws a non-glass lights_LOD0 subsection."""
    for s in sections:
        if s.name not in popup_names:
            continue
        for sub in s.subsections:
            if sub.lod != 0 or not sub.triangles():
                continue
            m = fm.resolve(s, sub, classifier)
            if m.role not in (fm.SKIP, fm.GLASS, fm.PAINT) and m.family == fm.LIGHTS:
                return True
    return False


def _merge_swap_up_sky(cur_sky: dict, current: list, swap_up_names: set[str], swap_up_occluders: tuple) -> None:
    """Bake vertex sky AO for FM4 0x4C53 UP sections without stowed DOWN lids occluding them."""
    from dsfforza.convert import forza2dsf

    swap_secs = [s for s in current if s.name in swap_up_names and s.lod0_vertices]
    if not swap_secs:
        return
    cur_sky.update(forza2dsf.body_skies(swap_secs, 0, occluders=swap_up_occluders))


def _shell_plan(car, cf: CockpitFit, opts: CockpitOptions, log) -> tuple[list, list[int], set[int], int]:
    """Select main-carbin outer shell sections and finest needed shell LOD.

    When a real LOD-0 cockpit is active (`cf.lod0_atlases`), Forza's `_lod0.carbin`
    never includes cabin sections matching the 20-substring LOD-0 cabin allowlist
    (`fm.is_cockpit_cabin`, FH1 0x82da03d0 / FM4 0x828f9c30), excluding stray main-carbin
    `steering_wheel001` (5 cars) and duplicate `seatL`/`seatR` sections (11 cars).
    """
    shell = []
    if opts.shell:
        skip = (
            {n.lower() for n in cf.static}
            | {n.lower() for n in cf.shell_skip}
            | {p.name.lower() for poses in cf.needles.values() for p in poses.values()}
        )
        shell = [
            s
            for s in car.body
            if s.name.lower() not in skip
            and not SHELL_SKIP.match(s.name)
            and not (cf.lod0_atlases and fm.is_cockpit_cabin(s.name))
        ]
    shell_lods = sorted({sub.lod for s in shell for sub in s.subsections if sub.lod > 0})
    shell_ids = {id(s) for s in shell}
    shell_lod = opts.shell_lod
    while shell and shell_lod > 1:
        closed = shell_closes(shell, max((l for l in shell_lods if l <= shell_lod), default=shell_lod), cf)
        if not closed:
            break
        log(f"cockpit shell: LOD {shell_lod} closes the {closed}; trying LOD {shell_lod - 1}")
        shell_lod -= 1
    return shell, shell_lods, shell_ids, shell_lod


def _strip_merged_cabin_shell(shell: list, car_body: list, lod: int, *, lod0_atlases: bool) -> list:
    """Drop main-carbin `body`'s low-poly `interior`-technique subsections when a real
    LOD-0 cockpit is active and `car.body`'s own `interior` section has 0 triangles at
    `lod` (Forza merged the exterior-view cabin into `body`, e.g. POR_17_911GT3RSR_11;
    absent from `_lod0.carbin`). Keeps legitimate exterior headrest/hatch `interior`
    subsections on cars whose main `interior` section is populated."""
    import copy

    if not lod0_atlases or not shell or not lod:
        return shell
    has_main_interior = any(
        len(carbin.sub_tri_array(sub))
        for s in car_body
        if s.name.lower() == "interior"
        for sub in s.subsections
        if sub.lod == lod
    )
    if has_main_interior:
        return shell
    out = []
    for s in shell:
        if s.name.lower() == "body":
            subs = [sub for sub in s.subsections if sub.lod != lod or sub.material.lower() != "interior"]
            if len(subs) != len(s.subsections):
                s = copy.copy(s)
                s.subsections = subs
        out.append(s)
    return out


def _cull_shell(
    shell: list[carbin.Section],
    lod: int,
    uncropped_sections: list[carbin.Section],
    popup_names: set[str],
    swap_down_set: frozenset[str],
    eyes: list[tuple],
    resolution: int,
    *,
    shell_popup_poses: dict[str, tuple] | None = None,
) -> list[carbin.Section]:
    """Visibility-cull the exterior shell at `lod` against stationary cockpit occluders
    (excluding animated pop-up headlamp lids and stowed FM4 `0x4C53` `swap_down_set` lids
    so shell geometry behind opening/stowed lids stays visible) plus the shell itself.

    When `shell_popup_poses` is non-empty (shell-resident `0x4C48` FM4 hinged pods),
    stationary shell sections are culled with moving pods excluded and moving pods are
    sweep-culled across all frames in `shell_popup_poses` (`POPUP_CULL_FRACS`)."""
    from dsfforza.convert.cockpit.visibility import visible_triangles

    occ = [s for s in uncropped_sections if s.name not in popup_names and s.name not in swap_down_set]
    base = len(occ)
    moving_names = set(shell_popup_poses) if shell_popup_poses else set()
    has_down = bool(swap_down_set and any(s.name in swap_down_set for s in shell))
    has_moving = bool(moving_names and any(s.name in moving_names for s in shell))
    if not has_down and not has_moving:
        vis = visible_triangles([*occ, *shell], eyes, resolution, lods=[0] * base + [lod] * len(shell))
        kept = {(si - base, ui): tris for (si, ui), tris in vis.items() if si >= base}
        culled = cull_sections(shell, kept, lod=lod)
        return [s for s in culled if any(sub.lod == lod and len(carbin.sub_tri_array(sub)) for sub in s.subsections)]

    stationary = [s for s in shell if s.name not in swap_down_set and s.name not in moving_names]
    down = [s for s in shell if s.name in swap_down_set]
    moving = [s for s in shell if s.name in moving_names]
    # Stationary shell sections are culled without stowed/moving lids in the occluder set.
    vis_stat = visible_triangles([*occ, *stationary], eyes, resolution, lods=[0] * base + [lod] * len(stationary))
    kept_stat = {(si - base, ui): tris for (si, ui), tris in vis_stat.items() if si >= base}
    culled_by_id = dict(zip((id(s) for s in stationary), cull_sections(stationary, kept_stat, lod=lod), strict=True))
    if down:
        down_base = base + len(stationary)
        vis_down = visible_triangles(
            [*occ, *stationary, *down],
            eyes,
            resolution,
            lods=[0] * base + [lod] * (len(stationary) + len(down)),
        )
        kept_down = {(si - down_base, ui): tris for (si, ui), tris in vis_down.items() if si >= down_base}
        culled_by_id.update(zip((id(s) for s in down), cull_sections(down, kept_down, lod=lod), strict=True))
    if moving and shell_popup_poses:
        mov_base = base + len(stationary)
        n_frames = len(next(iter(shell_popup_poses.values())))
        kept_mov: dict[tuple[int, int], set[int]] = {}
        mov_lods = [0] * base + [lod] * (len(stationary) + len(moving))
        for frame in range(n_frames):
            posed = [_transform_section_lod(s, shell_popup_poses[s.name][frame], lod=lod) for s in moving]
            vis_mov = visible_triangles([*occ, *stationary, *posed], eyes, resolution, lods=mov_lods)
            for (si, ui), tris in vis_mov.items():
                if si < mov_base:
                    continue
                key = (si - mov_base, ui)
                if key in kept_mov:
                    kept_mov[key].update(tris)
                else:
                    kept_mov[key] = set(tris)
        culled_by_id.update(zip((id(s) for s in moving), cull_sections(moving, kept_mov, lod=lod), strict=True))
    merged = [culled_by_id[id(s)] for s in shell]
    return [s for s in merged if any(sub.lod == lod and len(carbin.sub_tri_array(sub)) for sub in s.subsections)]


def _prepare_shell(
    car,
    shell: list,
    shell_ids: set[int],
    lod: int,
    native_trim_lods,
    *,
    lod0_atlases: bool,
) -> tuple[list, set[int]]:
    """Apply pre-native trim classification and strip merged exterior-cabin `body:interior`."""
    if shell and lod and lod in native_trim_lods:
        # Kind 1 still draws the exterior shell with its original atlas.
        # Keep its colour classes separate from the native kind 0/2 mesh.
        from dsfforza.convert import decals

        tagged = decals.classified_body(car.body, car.folder, {lod})
        shell = [new for old, new in zip(car.body, tagged, strict=True) if id(old) in shell_ids]
    shell = _strip_merged_cabin_shell(shell, car.body, lod, lod0_atlases=lod0_atlases)
    return shell, {id(s) for s in shell}


def _popup_swap_report(cf: CockpitFit, current: list, swap_down_names: tuple[str, ...], kept_swap_up: set[str]) -> dict:
    """Summary of FM4 0x4C53 swap bindings and kept kind-1 UP triangle counts."""
    swap = cf.popup_swap
    if swap is None or not swap_down_names:
        return {}
    return {
        "down_slot": swap.down_slot,
        "down_model": swap.down_model,
        "up_slot": swap.up_slot,
        "up_model": swap.up_model,
        "down_sections": list(swap_down_names),
        "up_sections": {
            s.name: sum(len(sub.triangles()) for sub in s.subsections if sub.lod == 0)
            for s in current
            if s.name in kept_swap_up
        },
    }


def _cockpit_occluder_sets(
    car_body,
    uncropped_sections: list,
    *,
    kept_swap_up: set[str],
    swap_down_set: frozenset[str],
    swap_up_raw: list,
    popup_open_mats: dict,
) -> tuple[tuple, tuple, tuple, tuple]:
    """Build complete uncropped occluder tuples for cockpit/shell/chase sky baking (#597, #1026):
    `(cockpit_occluders, apillar_occluders, swap_up_occluders, popup_open_occluders)`.

    Deduplicates coarse LOD-1 `car.body` sections whose lowercased names already exist in
    `uncropped_sections` (`hooda`, `mirrorL`, `mirrorR`, ...) so LOD-1 chords cannot
    falsely self-occlude LOD-0 exterior cockpit geometry. Keeps LOD-1 `body` in
    `cockpit_occluders` for cabin/shell/chase (supplying the outer roof skin paired with
    inward `interior:headliner`), while omitting LOD-1 `body` from `apillar_occluders`
    because `_cockpit.carbin` splits the A-pillars, windscreen frame and cowl out of `body`
    into LOD-0 `a_pillar`.
    """
    from dsfforza.convert.cockpit.chase import LOD1_CABIN

    cp_names = {s.name.lower() for s in uncropped_sections}
    body_occ = tuple(
        s
        for s in car_body
        if s.name.lower() not in LOD1_CABIN
        and s.name.lower() not in cp_names
        and not s.name.lower().startswith(("wheel", "blur"))
    )
    cockpit_occluders = (*body_occ, *uncropped_sections)
    apillar_occluders = (*(s for s in body_occ if s.name.lower() != "body"), *uncropped_sections)
    swap_up_occluders = (
        (
            *(s for s in body_occ if s.name not in swap_down_set),
            *(s for s in uncropped_sections if s.name not in swap_down_set),
            *swap_up_raw,
        )
        if kept_swap_up
        else ()
    )
    popup_open_occluders = (
        (
            *(
                _transform_section_lod(s, popup_open_mats[s.name], lod=1) if s.name in popup_open_mats else s
                for s in body_occ
            ),
            *(
                transform_section_lod0(s, popup_open_mats[s.name]) if s.name in popup_open_mats else s
                for s in uncropped_sections
            ),
        )
        if popup_open_mats
        else ()
    )
    return cockpit_occluders, apillar_occluders, swap_up_occluders, popup_open_occluders


def _trace_cockpit_skies(
    current: list,
    shell: list,
    shell_lod: int,
    chase_current: list,
    *,
    cockpit_occluders: tuple,
    apillar_occluders: tuple,
    popup_open_mats: dict,
    popup_open_occluders: tuple,
    kept_swap_up: set[str],
    swap_up_occluders: tuple,
    want_chase: bool,
) -> tuple[dict, dict, dict | None]:
    """Compute `(cur_sky, shell_sky, chase_sky)` for one cockpit ladder attempt (#597, #1026)."""
    from dsfforza.convert import forza2dsf

    stationary_cur = [s for s in current if s.name not in kept_swap_up] if kept_swap_up else current
    apillar_cur = [s for s in stationary_cur if s.name.lower() == "a_pillar"]
    other_cur = [s for s in stationary_cur if s.name.lower() != "a_pillar"]
    sky_groups = [(other_cur, 0)]
    if shell:
        sky_groups.append((shell, shell_lod))
    if want_chase and chase_current:
        sky_groups.append((chase_current, 0))
    skies_all = forza2dsf.body_skies_multi(sky_groups, occluders=cockpit_occluders)
    cur_sky = dict(skies_all[0])
    if apillar_cur:
        cur_sky.update(forza2dsf.body_skies(apillar_cur, 0, occluders=apillar_occluders))
    if popup_open_mats:
        _merge_popup_open_sky(cur_sky, current, popup_open_mats, popup_open_occluders, lod=0)
    if kept_swap_up:
        _merge_swap_up_sky(cur_sky, current, kept_swap_up, swap_up_occluders)
    shell_sky = dict(skies_all[1]) if shell else {}
    if popup_open_mats and shell:
        _merge_popup_open_sky(shell_sky, shell, popup_open_mats, popup_open_occluders, lod=shell_lod)
    chase_sky = skies_all[-1] if (want_chase and chase_current) else None
    return cur_sky, shell_sky, chase_sky


def _merge_popup_open_sky(
    cur_sky: dict,
    current: list,
    open_mats: dict,
    open_occluders: tuple,
    *,
    lod: int = 0,
) -> None:
    """Pop-up pods stowed inside the nose have near-zero closed-pose sky AO; combine with
    their raised open-pose sky AO so pods lifted above the bonnet match outdoor lighting."""
    import numpy as np

    from dsfforza.convert import forza2dsf

    paired = []
    for s in current:
        if s.name not in open_mats:
            continue
        pool = s.lod0_vertices if lod == 0 else s.lod_vertices
        if not pool:
            continue
        paired.append((pool, _transform_section_lod(s, open_mats[s.name], lod=lod)))
    if not paired:
        return
    open_sky = forza2dsf.body_skies([o for _, o in paired], lod, occluders=open_occluders)
    for orig_pool, posed in paired:
        posed_pool = posed.lod0_vertices if lod == 0 else posed.lod_vertices
        orig_id = id(orig_pool)
        posed_id = id(posed_pool)
        if orig_id in cur_sky and posed_id in open_sky:
            cur_sky[orig_id] = np.maximum(cur_sky[orig_id], open_sky[posed_id])


def _chnk_layout_total(specs: list[tuple[int, int, int]]) -> int:
    """Exact CHNK serialized byte length matching `chnk.layout` for `(align_log2, name_len, size)`."""
    from dsfforza.formats.chnk import ENTRY, HEADER

    pos = HEADER.size + ENTRY.size * len(specs)
    largest = 0
    for align_log2, name_len, size in specs:
        largest = max(largest, align_log2)
        mask = (1 << align_log2) - 1
        if mask:
            pos = (pos + mask) & ~mask
        pos = (pos + ((size + 3) & ~3) + name_len + mask) & ~mask
    if largest:
        lmask = (1 << largest) - 1
        pos = (pos + lmask) & ~lmask
    return pos


def _chnk_layout_upper(specs: list[tuple[int, int, int]]) -> int:
    """Strict order- and partition-independent linear upper bound on `chnk.layout` byte length.

    For every child `(align_log2, name_len, size)`, `chnk.layout` adds at most `mask` bytes
    before, `((size + 3) & ~3) + name_len <= size + 3 + name_len` for the payload + name,
    and at most `mask` bytes after, plus at most `lmask` trailing container alignment bytes.
    Because `size` enters strictly linearly, placing any total variable payload `S` on one
    child dominates every partition `sum(s_i) <= S` in every child ordering.
    """
    from dsfforza.formats.chnk import ENTRY, HEADER

    total = HEADER.size + ENTRY.size * len(specs)
    largest = 0
    for align_log2, name_len, size in specs:
        largest = max(largest, align_log2)
        mask = (1 << align_log2) - 1
        total += 2 * mask + size + 3 + name_len
    if largest:
        total += (1 << largest) - 1
    return total


def _entry_size_with_child_overrides(entry, overrides: dict[int, int]) -> int:
    """Exact CHNK size of `entry` when direct children `id(c)` take sizes from `overrides`."""
    from dsfforza.formats.chnk import entry_size

    specs = [
        (c.align_log2, len(c.name_raw), overrides[id(c)] if id(c) in overrides else entry_size(c))
        for c in (entry.children or ())
    ]
    return _chnk_layout_total(specs)


def _entry_size_upper_with_child_overrides(entry, overrides: dict[int, int]) -> int:
    """Strict order-independent CHNK upper bound when direct children take upper-bound sizes."""
    from dsfforza.formats.chnk import entry_size

    specs = [
        (c.align_log2, len(c.name_raw), overrides[id(c)] if id(c) in overrides else entry_size(c))
        for c in (entry.children or ())
    ]
    return _chnk_layout_upper(specs)


def _install_pass_materials(
    stream,
    drsp,
    texc,
    lights_template,
    t_cur,
    mats: InteriorMaterials,
    seed: bytes,
    base_layout: dict,
    decal_plan_cur,
):
    from dsfforza.convert import decals
    from dsfforza.convert import dsf_materials as dm

    pass_layout = dict(base_layout)
    gloss = {}
    if t_cur.gloss_materials:
        template, template_tex = lights_template
        prefix = seed[:3] + bytes([seed[3] ^ 0x2B])
        gloss = dm.add_gloss(stream, drsp, template, t_cur.gloss_materials, prefix, {template_tex: mats.texture})
        pass_layout.update(dict.fromkeys(gloss.values(), dm.STRIDES[dm.LIGHTS_MAT]))
    decal_mats, decal_tex_uids, decal_optics_order = {}, {}, {}
    if decal_plan_cur is not None and decal_plan_cur.materials:
        decal_mats, decal_tex_uids, decal_layout = decals.install_cockpit(
            stream,
            drsp,
            lights_template[0],
            decal_plan_cur,
            seed,
            tex_template=texc,
            optics_order=decal_optics_order,
        )
        pass_layout.update(decal_layout)
    return pass_layout, gloss, decal_mats, decal_tex_uids, decal_optics_order


def _fit_pass_decals(interior, mdxn, drsp, decal_tex_uids: dict, opts: CockpitOptions, pass_log):
    from dsfforza.convert import decals
    from dsfforza.formats.chnk import entry_size

    sz = entry_size(mdxn)
    rsz = vehc_read_size(interior)
    over_cur = _interior_over(sz, rsz, opts)
    mips_skipped: dict[str, int] = {}
    final_decal_bytes: dict[str, int] | None = None
    if over_cur and decal_tex_uids:
        mips_skipped, final_decal_bytes = decals.fit_cockpit(
            drsp,
            decal_tex_uids,
            lambda: bool(_interior_over(entry_size(mdxn), vehc_read_size(interior), opts)),
            pass_log,
        )
        sz = entry_size(mdxn)
        rsz = vehc_read_size(interior)
        over_cur = _interior_over(sz, rsz, opts)
    return sz, rsz, over_cur, mips_skipped, final_decal_bytes


def _decal_skip_classifier(base_classifier, routed_keys: set[tuple[str, str]]):
    """Wrap `base_classifier` so subsections routed to kind-1 `FORZA_Decal_LOD1` (or empty
    alpha-tested cutouts) return `(fm.SKIP, None)` to `Texturing` and `ChaseBinding`."""
    if not routed_keys:
        return base_classifier

    def classify_without_decals(name: str, section: str | None = None):
        if section is not None and (section, name.lower()) in routed_keys:
            return fm.SKIP, None
        if getattr(base_classifier, "section_aware", False):
            return base_classifier(name, section)
        return base_classifier(name)

    classify_without_decals.section_aware = True
    return classify_without_decals


def _probe_tex_mat_specs(
    original_children: list,
    texc,
    dds_placeholder_len: int,
    lights_template,
    digital_pre,
    gloss_count: int,
    decal_tex_sizes: tuple[int, ...] = (),
    decal_mat_count: int = 0,
) -> tuple[list[tuple[int, int, int]], int, int]:
    """CHNK specs and `(n_tex, n_mat)` for kept TEXC/MACO, gloss copies, decals, and digital dash."""
    from dsfforza.formats.chnk import entry_size
    from dsfforza.formats.vehicle_mesh import child

    dxtc = child(texc, "DXTC")
    texc_new_sz = _entry_size_with_child_overrides(texc, {id(dxtc): dds_placeholder_len})
    specs: list[tuple[int, int, int]] = []
    n_tex, n_mat = 0, 0
    for c in original_children:
        if c.tag == "TEXC":
            n_tex += 1
            specs.append((c.align_log2, len(c.name_raw), texc_new_sz if c is texc else entry_size(c)))
        elif c.tag == "MACO":
            n_mat += 1
            specs.append((c.align_log2, len(c.name_raw), entry_size(c)))
    if lights_template is not None and gloss_count > 0:
        lt_maco = lights_template[0]
        specs.extend([(lt_maco.align_log2, len(lt_maco.name_raw), entry_size(lt_maco))] * gloss_count)
        n_mat += gloss_count
    if lights_template is not None and (decal_tex_sizes or decal_mat_count):
        for d_sz in decal_tex_sizes:
            t_sz = _entry_size_with_child_overrides(texc, {id(dxtc): d_sz})
            specs.append((texc.align_log2, len(texc.name_raw), t_sz))
            n_tex += 1
        if decal_mat_count > 0:
            lt_maco = lights_template[0]
            # Multi-base MACOs add 6 g_texBase1..6 MARPs per pass (~13.4 KiB max vs 12 KiB single-base).
            m_sz = max(entry_size(lt_maco), 16384)
            specs.extend([(lt_maco.align_log2, len(lt_maco.name_raw), m_sz)] * decal_mat_count)
            n_mat += decal_mat_count
    if digital_pre is not None:
        d_dds, d_mat = digital_pre[1], digital_pre[2]
        d_tex_sz = _entry_size_with_child_overrides(texc, {id(dxtc): len(d_dds)})
        specs.append((texc.align_log2, len(texc.name_raw), d_tex_sz))
        specs.append((d_mat.align_log2, len(d_mat.name_raw), entry_size(d_mat)))
        n_tex += 1
        n_mat += 1
    return specs, n_tex, n_mat


def _vxck_upper_size(vt, vxdp_sz: int, vxdt_sz: int) -> int:
    from dsfforza.formats.chnk import entry_size

    sizes = {"VXHD": 16, "VXDP": vxdp_sz, "VXDT": vxdt_sz}
    return _chnk_layout_upper([(c.align_log2, len(c.name_raw), sizes.get(c.tag, entry_size(c))) for c in vt.children])


def _probe_vxck_specs(
    stream,
    original_children: list,
    layout: dict,
    mats: InteriorMaterials,
    lights_template,
    digital_pre,
    mesh_tris: int,
    needle_tris: int,
    max_subs: int,
    *,
    has_decals: bool = False,
) -> list[tuple[int, int, int]]:
    """Worst-case CHNK specs across all vertex-buffer strides `rebuild_drsp` may emit."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child, payload

    possible_strides: set[int] = {s for s, _ in layout.values()}
    if lights_template is not None:
        possible_strides.add(dm.STRIDES[dm.LIGHTS_MAT][0])
    if has_decals:
        possible_strides.add(32)
    digital_verts = len(digital_pre[7]) if digital_pre is not None else 0
    digital_stride = digital_pre[4] if digital_pre is not None else 0
    d_templates = digital_pre[6] if digital_pre is not None else {}
    if digital_pre is not None:
        possible_strides.add(digital_stride)

    vxck_by_stride: dict[int, list] = {}
    for c in original_children:
        if c.tag == "VXCK":
            st = struct.unpack_from("<I", payload(stream, child(c, "VXHD")), 12)[0]
            if st in possible_strides:
                vxck_by_stride.setdefault(st, []).append(c)
    for st, tpl in d_templates.items():
        if st in possible_strides:
            vxck_by_stride.setdefault(st, []).append(tpl)

    max_mesh_stride = max(possible_strides, default=0)
    needle_stride = layout[mats.needles][0] if mats.needles is not None and mats.needles in layout else 0
    max_vxdt = 3 * mesh_tris * max_mesh_stride + 3 * needle_tris * needle_stride + digital_verts * digital_stride
    max_vxdp = 9 * max_subs  # 8-byte submodel UID + 1-byte flag per submodel in VXDP
    out: list[tuple[int, int, int]] = []
    for vi, tpls in enumerate(vxck_by_stride.values()):
        vxdt_sz = max_vxdt if vi == 0 else 0
        vxdp_sz = max_vxdp if vi == 0 else 0
        out.append(
            (
                max(vt.align_log2 for vt in tpls),
                max(len(vt.name_raw) for vt in tpls),
                max(_vxck_upper_size(vt, vxdp_sz, vxdt_sz) for vt in tpls),
            )
        )
    return out


def _probe_size_upper(
    stream,
    interior,
    mdxn,
    drsp,
    original_children: list,
    texc,
    dds_placeholder_len: int,
    modl,
    host_modl: bytes,
    layout: dict,
    mats: InteriorMaterials,
    lights_template,
    digital_pre,
    gloss_count: int,
    mesh_tris: int,
    needle_tris: int,
    max_subs: int,
    decal_tex_sizes: tuple[int, ...] = (),
    decal_mat_count: int = 0,
) -> tuple[int, int]:
    """Strict closed-form CHNK upper bound on `(entry_size(mdxn), vehc_read_size(interior))`
    for a non-glass `build_pass`, derived directly from CHNK/MODL/SBBH/VXCK/IXCK/MDID formats."""
    from dsfforza.formats.chnk import entry_size
    from dsfforza.formats.vehicle_mesh import child

    drsp_specs, n_tex, n_mat = _probe_tex_mat_specs(
        original_children,
        texc,
        dds_placeholder_len,
        lights_template,
        digital_pre,
        gloss_count,
        decal_tex_sizes=decal_tex_sizes,
        decal_mat_count=decal_mat_count,
    )
    # SBMC: SBBH payload is fixed at 72 bytes (`<8s8s8s8sI12s8sII8s`).
    sbmc_t = next(c for c in original_children if c.tag == "SBMC")
    sbbh_c = sbmc_t.children[0]
    sbmc_sz = _chnk_layout_upper([(sbbh_c.align_log2, len(sbbh_c.name_raw), 72)])
    drsp_specs.extend([(sbmc_t.align_log2, len(sbmc_t.name_raw), sbmc_sz)] * max_subs)

    vxck_specs = _probe_vxck_specs(
        stream,
        original_children,
        layout,
        mats,
        lights_template,
        digital_pre,
        mesh_tris,
        needle_tris,
        max_subs,
        has_decals=decal_mat_count > 0,
    )
    drsp_specs.extend(vxck_specs)

    # IXCK: IXHD (template size), IXDP (8 B/submodel), IXDT (6 B/triangle).
    ixck_t = next(c for c in original_children if c.tag == "IXCK")
    digital_tris = len(digital_pre[8]) if digital_pre is not None else 0
    ix_sizes = {"IXDP": 8 * max_subs, "IXDT": 6 * (mesh_tris + needle_tris + digital_tris)}
    ixck_sz = _chnk_layout_upper(
        [(c.align_log2, len(c.name_raw), ix_sizes.get(c.tag, entry_size(c))) for c in ixck_t.children]
    )
    drsp_specs.append((ixck_t.align_log2, len(ixck_t.name_raw), ixck_sz))

    # MDID: 8 bytes per UID (TEXC + MACO + SBMC + VXCK + 1 IXCK).
    mdid_t = next(c for c in original_children if c.tag == "MDID")
    drsp_specs.append((mdid_t.align_log2, len(mdid_t.name_raw), 8 * (n_tex + n_mat + max_subs + len(vxck_specs) + 1)))

    mdxn_upper = _entry_size_upper_with_child_overrides(mdxn, {id(drsp): _chnk_layout_upper(drsp_specs)})
    _part_count, host_lod_count, lod_offset, _ = struct.unpack_from("<4I", host_modl)
    # At most cabin_part and needle_part can each add INTERIOR_MASK if not already in host_masks.
    modl_upper = lod_offset + (host_lod_count + 2) * 16 + max_subs * 12
    nonr = child(interior, "NONR")
    nonr_upper = _entry_size_upper_with_child_overrides(nonr, {id(modl): modl_upper})
    vehc_upper = _entry_size_upper_with_child_overrides(interior, {id(mdxn): mdxn_upper, id(nonr): nonr_upper})
    return mdxn_upper, read_size(interior, vehc_upper)


def _plan_chase_solids(t, texturing, current, chase_current, needle_colours, *, packed: bool):
    """Compute chase cabin flats/swatches against `t` and ensure every required solid key is packed.

    When `t.add_extra_solids(extra)` returns False (because `t._has_art` is True), replanning `t`
    with the extra solids can drop trim-art regions under ART_MIN_SCALE_SHARE; recompute flats and
    swatches against the replanned `t` until every key needed by `ChaseBinding` is in `t.solids`.
    """
    from dsfforza.convert.cockpit.chase import chase_flats, chase_swatches

    needed_extra: dict = {}
    while True:
        flats = chase_flats(t, chase_current)
        swatches = chase_swatches(t, chase_current)
        extra = {
            k: k[1:] for k in (*flats.values(), *(v for v in swatches.values() if v is not None)) if k not in t.solids
        }
        if not extra:
            break
        if t.add_extra_solids(extra):
            packed = True
            break
        needed_extra.update(extra)
        t = texturing()
        t.plan(current, {0}, extra_solids={**needle_colours, **needed_extra})
        packed = True
    return t, flats, swatches, packed


def _is_bonnet_sub(section, sub, lid_owners: frozenset[tuple]) -> bool:
    """True when `sub` belongs to the bonnet (UPVH role 4): any `hood*` section
    (`damage/host.py` `section_rule`) or an FH4 `LidSection` whose `(bone, transform)`
    is uniquely owned by exterior `hooda` (`fh4.lid_accessories`, #1303)."""
    if section.name.lower().startswith("hood"):
        return True
    if not lid_owners:
        return False
    bind = getattr(sub, "lid_bind", None)
    return bind is not None and bind[0] == "hood" and bind[1:] in lid_owners


def _split_bonnet_sections(
    sections: list,
    lod: int,
    lid_owners: frozenset[tuple],
) -> tuple[list, list, dict[int, int]]:
    """Split `sections` at `lod` into `(regular, bonnet, copied_from)` without renaming any
    section, so `add_geometry` binds bonnet skins and co-moving role-4 `LidSection` draws to
    the bonnet transform while keeping unrelated `body`/`light_cover` draws on `(0, 0)`."""
    import copy

    regular, bonnet, copied_from = [], [], {}
    for sec in sections:
        reg_subs, bon_subs = [], []
        for sub in sec.subsections:
            if sub.lod != lod:
                continue
            if _is_bonnet_sub(sec, sub, lid_owners):
                bon_subs.append(sub)
            else:
                reg_subs.append(sub)
        if not bon_subs:
            regular.append(sec)
        elif not reg_subs:
            bonnet.append(sec)
        else:
            r_sec = copy.copy(sec)
            r_sec.subsections = reg_subs
            b_sec = copy.copy(sec)
            b_sec.subsections = bon_subs
            regular.append(r_sec)
            bonnet.append(b_sec)
            copied_from[id(r_sec)] = id(sec)
            copied_from[id(b_sec)] = id(sec)
    return regular, bonnet, copied_from


def _sub_opaque_tris(sub, routes: dict, sub_info: dict, decal_mats: dict, sub_dropped_fn):
    """Triangle index array for one opaque kind-1 subsection, excluding decal-unselected
    and `Texturing`-dropped alpha-cutout triangles so occluders match emitted geometry 1:1."""
    import numpy as np

    tri_arr = carbin.sub_tri_array(sub)
    if not len(tri_arr):
        return None
    route = routes.get(id(sub))
    if route is not None:
        info = sub_info.get(id(sub))
        if info is not None and decal_mats[info[0]][1].clip >= 0 and not route.selected.all():
            tri_arr = tri_arr[route.selected]
    elif callable(sub_dropped_fn):
        sub_drop = sub_dropped_fn(id(sub))
        if isinstance(sub_drop, (set, frozenset, list, tuple, np.ndarray)) and len(sub_drop):
            keep = np.ones(len(tri_arr), dtype=bool)
            for k in sub_drop:
                if isinstance(k, (int, np.integer)) and 0 <= int(k) < len(tri_arr):
                    keep[int(k)] = False
            tri_arr = tri_arr[keep]
    return tri_arr if len(tri_arr) else None


def _cockpit_occluder_tris(
    current_secs: list,
    current_shell: list,
    shell_lod: int,
    place,
    binding: CockpitBinding,
    shared: dict,
    decal_plan,
):
    """Opaque static kind-1 triangles in DSF model space (N, 3, 3) float64 for ray-trimming
    the windscreen rim from `eye_dsf`, or `None` when no kind-1 glass is drawn.

    Excludes animated `steering_wheel` (moving control, matching `cockpit/displays.py`),
    transparent glass, skipped subsections, unselected alpha-clipped decal triangles, and
    `Texturing`-dropped alpha-cutout triangles."""
    import numpy as np

    from dsfforza.convert import forza2dsf

    glass_mats = {forza2dsf.GLASS} | ({shared["glass"]} if shared.get("glass") else set())
    groups = [*(zip(current_secs, [0] * len(current_secs))), *(zip(current_shell, [shell_lod] * len(current_shell)))]
    opaque_subs = []
    has_glass = False
    for sec, target_lod in groups:
        if sec.name.lower() == "steering_wheel":
            continue
        for sub in sec.subsections:
            if sub.lod != target_lod:
                continue
            mat = binding.material(sec, sub, shared)
            if mat is None:
                continue
            if mat in glass_mats:
                has_glass = True
                continue
            opaque_subs.append((sec, sub))
    if not has_glass or not opaque_subs:
        return None
    p_arr_fn = getattr(place, "points_array", None)
    pool_cache: dict[int, np.ndarray] = {}
    chunks: list[np.ndarray] = []
    routes = decal_plan.routes if decal_plan is not None else {}
    sub_info = decal_plan.sub_info if decal_plan is not None else {}
    decal_mats = decal_plan.materials if decal_plan is not None else {}
    tex = getattr(binding, "texturing", None)
    sub_dropped_fn = getattr(tex, "_sub_dropped", None) if tex is not None else None
    for sec, sub in opaque_subs:
        tri_arr = _sub_opaque_tris(sub, routes, sub_info, decal_mats, sub_dropped_fn)
        if tri_arr is None:
            continue
        pool = sec.vertices_for(sub)
        pid = id(pool)
        pts_dsf = pool_cache.get(pid)
        if pts_dsf is None:
            pos = carbin.pool_arrays(pool)[0]
            pts_dsf = (
                np.asarray(p_arr_fn(pos), dtype=np.float64)
                if p_arr_fn is not None
                else np.asarray([place.point(p) for p in pos.tolist()], dtype=np.float64)
            )
            pool_cache[pid] = pts_dsf
        chunks.append(pts_dsf[tri_arr])
    if not chunks:
        return None
    return np.ascontiguousarray(chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0), dtype=np.float64)


def _add_cockpit_geometry(
    builder,
    sections: list,
    lod: int,
    place,
    binding,
    shared: dict,
    skin: dict[str, bytes],
    glass_links: dict | None,
    host_glass,
    sky_map: dict,
    bonnet_skin: bytes | None,
    bonnet_lid_owners: frozenset[tuple],
) -> list:
    """Add kind-1 cockpit or shell sections, binding bonnet skins and co-moving role-4
    accessories to `bonnet_skin` without altering unrelated section bindings (#1303)."""
    from dsfforza.convert import forza2dsf

    if bonnet_skin is None:
        regular, bonnet = sections, []
    else:
        regular, bonnet, copied_from = _split_bonnet_sections(sections, lod, bonnet_lid_owners)
        extra = {cid for cid, oid in copied_from.items() if oid in binding.shell_ids}
        if extra:
            binding.shell_ids = binding.shell_ids | extra
    subs = []
    if regular:
        subs += forza2dsf.add_geometry(
            builder,
            regular,
            lod,
            place,
            wheel=False,
            textures=binding,
            merge=True,
            shared=shared,
            skin=skin,
            glass_links=glass_links,
            glass_rect=forza2dsf.INTERIOR_GLASS_RECT,
            host_glass=host_glass,
            sky_map=sky_map,
        )
    if bonnet:
        bon_skin = {**skin, **{s.name: bonnet_skin for s in bonnet}}
        subs += forza2dsf.add_geometry(
            builder,
            bonnet,
            lod,
            place,
            wheel=False,
            textures=binding,
            merge=True,
            shared=shared,
            skin=bon_skin,
            glass_links=glass_links,
            glass_rect=forza2dsf.INTERIOR_GLASS_RECT,
            host_glass=host_glass,
            sky_map=sky_map,
        )
    return subs


def convert_interior(
    stream,
    interior,
    car,
    cf: CockpitFit,
    place,
    seed: bytes,
    paint_uv,
    opts: CockpitOptions,
    wheel_skin: bytes,
    log=print,
    glass_links: dict | None = None,
    glass_skin: dict | None = None,
    bonnet_skin: bytes | None = None,
    bonnet_lid_owners: frozenset[tuple] = frozenset(),
    layout: dict | None = None,
    lights_template=None,
    chase=None,
    vo3d_data: bytes | None = None,
    backing_vo3d_data: bytes | None = None,
    native_trim_lods=frozenset(),
    base_textures=(),
    shared_decal_uids: dict[str, list[bytes]] | None = None,
) -> dict:
    """Rebuild the interior entry (kind 1) from the Forza cockpit, in place.

    Cockpit sections (LOD 0) minus the race cage and, by default, the
    headlights; triangles never seen from the head (cube-map visibility from
    the eye and 8 cm either side, glass transparent) are dropped. The outer
    body from the main carbin at `shell_lod` (default 1), visibility-culled
    from the head alongside the cockpit, fills the window views. If the MDXN
    is over `mdxn_limit` or the kind-1 VEHC spool read size is over
    `read_limit`, merge the nearest gloss pair until it fits or only one remains,
    then retry cockpit and shell with growing vertex clusters (DECIMATE_LADDER).
    lights_template: (Lights MACO, its texture UID) of the car (forza2dsf.lights_template):
    the outside parts the cockpit holds then take Forza's specular and reflection from
    copies of it, as on the exterior; None: no gloss.
    chase: a chase.ChaseCabin. The cockpit's cabin, whole and in the cullings an exterior
    over its size checks falls back to, is planned into the same atlas, and handed back in
    it with the binding, for the exterior entry."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf
    from dsfforza.formats.dds import DEFAULT_MIPS
    from dsfforza.formats.vehicle_mesh import child

    # layout: the conversion's material layouts (forza2dsf.convert's), plus the interior's.
    mats = host_interior(stream, interior, layout)
    layout = {**(forza2dsf.MATERIAL_LAYOUT if layout is None else layout), **mats.layout}
    mdxn = child(interior, "MDXN")
    drsp = child(mdxn, "DRSP")
    original_children = list(drsp.children)
    texc = next(
        e for e in drsp.children if e.tag == "TEXC" and dm.current(stream, child(e, "UIDC"))[:8] == mats.texture
    )
    host_dds = dm.current(stream, child(texc, "DXTC"))
    height, width = struct.unpack_from("<II", host_dds, 12)
    mips = struct.unpack_from("<I", host_dds, 28)[0] or DEFAULT_MIPS
    modl = child(child(interior, "NONR"), "MODL")
    host_modl = dm.current(stream, modl)

    replaced_displays = getattr(cf.digital_plan, "replaced_subsections", None)
    body_names = {s.name for s in getattr(car, "body", ())}
    popup_map = _resolve_popup_panels(car, cf, place, shell_names=body_names)
    popup_names = {n for n in popup_map if n in cf.static}
    swap_down_names, _swap_up_names, swap_up_raw = _resolve_popup_swap(car, cf)
    swap_down_set = frozenset(swap_down_names)
    static = _restore_unrendered_displays(
        {
            n: s
            for n, s in cf.static.items()
            if n not in SKIP_SECTIONS and (opts.headlights or n in popup_names or not LIGHT_SECTIONS.search(n))
        },
        replaced_displays,
        mats.needles,
    )
    animated = {f: g for f, g in cf.gauges.items() if f in GAUGE_IDS and mats.needles is not None}
    # Needles without a DSF gauge stay as static geometry at Forza's derived idle/operating
    # pose (CCar::UpdatePresentation FM4 0x82344c60 / FH1 0x824d5df8 -> eval_ticks).
    for family, poses in cf.needles.items():
        if family in animated:
            continue
        pose = parked_needle(poses, cf.gauges.get(family), cf.parked_params.get(family, 0.0))
        static[pose.name] = pose
    names = list(static)
    uncropped_sections = [static[n] for n in names]
    sections = list(uncropped_sections)
    shell, shell_lods, shell_ids, shell_lod = _shell_plan(car, cf, opts, log)
    target_shell_lod = max((l for l in shell_lods if l <= shell_lod), default=shell_lods[0] if shell_lods else 0)
    if not target_shell_lod:
        shell, shell_ids = [], set()
    else:
        shell, shell_ids = _prepare_shell(
            car, shell, shell_ids, target_shell_lod, native_trim_lods, lod0_atlases=cf.lod0_atlases
        )
    shell_popup_names = {s.name for s in shell if s.name in popup_map and s.name not in popup_names}
    popup_open_mats = {
        n: popup_forza_matrix(p, place, 1.0) for n, p in popup_map.items() if n in popup_names or n in shell_popup_names
    }
    culled_report = None
    if opts.cull:
        # From the head camera (cf.camera if overridden, else cf.eye) and a
        # head-movement volume around it. Animated pop-up headlamps are evaluated across
        # their UPVH travel (POPUP_CULL_FRACS) so pods hidden flush at rest survive culling.
        e = cf.camera or cf.eye
        eyes = [_add(e, o) for o in cull_offsets(vo3d_data)] + ([cf.eye] if cf.camera else [])
        popup_poses = {
            n: tuple(popup_forza_matrix(popup_map[n], place, f) for f in POPUP_CULL_FRACS) for n in popup_names
        }
        shell_popup_poses = {
            n: tuple(popup_forza_matrix(popup_map[n], place, f) for f in POPUP_CULL_FRACS) for n in shell_popup_names
        }
        before = sum(
            len(carbin.sub_tri_array(sub)) for s in (*sections, *swap_up_raw) for sub in s.subsections if sub.lod == 0
        )
        sections = cull_sections(
            sections, visible_triangles_animated(sections, eyes, opts.cull_resolution, popup_poses)
        )
        culled_up = _cull_swap_up(
            swap_up_raw, uncropped_sections, shell, target_shell_lod, swap_down_set, eyes, opts.cull_resolution
        )
        sections.extend(culled_up)
        after = sum(len(carbin.sub_tri_array(sub)) for s in sections for sub in s.subsections if sub.lod == 0)
        culled_report = {"triangles_before": before, "triangles_after": after}
        log(f"cockpit visibility: {after} of {before} triangles seen from the head")
        if shell and target_shell_lod:
            sh_before = sum(
                len(carbin.sub_tri_array(sub)) for s in shell for sub in s.subsections if sub.lod == target_shell_lod
            )
            shell = _cull_shell(
                shell,
                target_shell_lod,
                uncropped_sections,
                popup_names,
                swap_down_set,
                eyes,
                opts.cull_resolution,
                shell_popup_poses=shell_popup_poses,
            )
            shell_ids = {id(s) for s in shell}
            sh_after = sum(
                len(carbin.sub_tri_array(sub)) for s in shell for sub in s.subsections if sub.lod == target_shell_lod
            )
            culled_report.update(shell_before=sh_before, shell_after=sh_after)
            log(f"cockpit shell visibility (LOD {target_shell_lod}): {sh_after} of {sh_before} triangles seen")
    else:
        culled_up = list(swap_up_raw)
        sections.extend(culled_up)
    kept_swap_up = {s.name for s in culled_up}

    # Cull with the original opaque faces in place. Only the driver draw
    # changes material. The original section still occludes sky and chase.
    panel = getattr(getattr(car, "scene", None), "digital_panel", None)
    if panel is not None and mats.needles is not None and cf.digital_plan is None:
        cf = panel.bind(cf, sections, vo3d_data=backing_vo3d_data or vo3d_data, place=place)

    chase_whole: list = []  # the whole cabin; ring/rear cullings run lazily only if the exterior overflows
    if chase is not None:
        from dsfforza.convert.cockpit.chase import prepare_chase_cabin

        chase_whole = prepare_chase_cabin(chase, cf.static, replaced_displays=replaced_displays)
        r = chase.report
        log(
            f"chase cabin: {r['cockpit_cabin_triangles']} cockpit cabin triangles "
            f"(the LOD-1 cabin had {r['lod1_cabin_triangles']})"
        )

    atlases = _CockpitAtlasCache(car.folder, lod0=cf.lod0_atlases, read_only=True)
    resources = forza2dsf.Builder(seed[:3] + bytes([seed[3] ^ 0x55]))
    needle_colours, needle_uvs = _prepare_needles(
        stream, original_children, texc, host_dds, mats, resources, animated, atlases
    )
    needle_colours[("display",) + DISPLAY_COLOUR] = DISPLAY_COLOUR
    base_classifier = fm.classify_cockpit
    if not cf.lod0_atlases:
        # Main-carbin techniques, not the cockpit_ variants: no section rule.
        def base_classifier(name):
            role, family = fm.classify_cockpit(name)
            return role, fm.NODAMAGE if family == fm.INTERIOR else family

    classifier = _swap_classifier(base_classifier, kept_swap_up, lod0_atlases=cf.lod0_atlases)
    need_lights = opts.headlights or _sections_need_lights(sections, popup_names, classifier)
    need_main_nd = cf.lod0_atlases and _sections_need_family(sections, kept_swap_up, classifier, MAIN_NODAMAGE)
    need_main_lt = (
        _sections_need_family(sections, kept_swap_up, classifier, MAIN_LIGHTS if cf.lod0_atlases else fm.LIGHTS)
        if kept_swap_up
        else False
    )
    families = (
        ((fm.NODAMAGE, fm.INTERIOR) if cf.lod0_atlases else (fm.NODAMAGE,))
        + ((fm.LIGHTS,) if need_lights or (not cf.lod0_atlases and need_main_lt) else ())
        + ((MAIN_NODAMAGE,) if need_main_nd else ())
        + ((MAIN_LIGHTS,) if cf.lod0_atlases and need_main_lt else ())
    )
    atlas_weights = dict(opts.atlas_weights)
    if need_main_nd:
        atlas_weights[MAIN_NODAMAGE] = atlas_weights.get(fm.NODAMAGE, 1.0)
    if cf.lod0_atlases and need_main_lt:
        atlas_weights[MAIN_LIGHTS] = atlas_weights.get(fm.LIGHTS, 1.0)

    cockpit_occluders, apillar_occluders, swap_up_occluders, popup_open_occluders = _cockpit_occluder_sets(
        car.body,
        uncropped_sections,
        kept_swap_up=kept_swap_up,
        swap_down_set=swap_down_set,
        swap_up_raw=swap_up_raw,
        popup_open_mats=popup_open_mats,
    )
    popup_skin = {n: popup_map[n].skin for n in popup_names}
    if cf.popup_swap is not None:
        for n in kept_swap_up:
            popup_skin[n] = cf.popup_swap.up_skin
    shell_skin = {
        **(glass_skin or {}),
        **(dict.fromkeys(swap_down_names, cf.popup_swap.down_skin) if cf.popup_swap else {}),
        **{n: popup_map[n].skin for n in shell_popup_names},
    }

    active_shell_ids = set(shell_ids)

    def outside(section) -> bool:
        """The parts of the car's outside the interior entry draws: the cockpit carbin's
        exterior sections (bonnet, A-pillars, mirrors, glazing; fm.is_cockpit_exterior),
        and the shell. Synthetic converter cabin pods (`dsf_*`) stay inside."""
        if id(section) in active_shell_ids:
            return True
        return not section.name.lower().startswith("dsf_") and fm.is_cockpit_exterior(section.name)

    def gloss_filter(section, sub) -> bool:  # chrome takes the shared chrome (CockpitBinding)
        return outside(section) and fm.classify(sub.material)[0] != fm.CHROME

    # Every vanilla interior window with crack lines and rim shards (stream is the vanilla
    # archive): each converted window takes the set of the one it matches best
    # (glass.InteriorGlass, glass.donor_library, #459).
    host_glass = glass.donor_library(stream)
    ladder = [(cell, target_shell_lod) for cell in ([opts.decimate] if opts.decimate else DECIMATE_LADDER)]
    used_shell_lods = {target_shell_lod} if shell and target_shell_lod else set()

    car_settings = fm.shader_settings(car.folder)
    car_colours = parse_shader_colours(car.folder)
    wood_lin = _load_wood_linear(car.folder)
    flat_map, fallback_colours = _collect_flat_colours(
        sections,
        shell,
        chase_whole,
        shell_ids=shell_ids,
        used_shell_lods=used_shell_lods,
        outside=outside,
        classifier=classifier,
        families=families,
        atlases=atlases,
        car_settings=car_settings,
        car_colours=car_colours,
        wood_lin=wood_lin,
    )
    for colour in set(flat_map.values()) | fallback_colours:
        needle_colours[("flat",) + colour] = colour
    # Precompute loop-invariant digital-dash texture/geometry once across ladder attempts.
    digital_pre = None
    if cf.digital_plan is not None and mats.needles is not None:
        from dsfforza.convert import digital_dash as dd

        dplan = cf.digital_plan
        dstride = dd.VANILLA_STRIDE
        digital_pre = (
            dplan,
            dd.dxt5_dds(dplan.width, dplan.height, dplan.rgba),
            dd.vanilla_material(stream),
            dd.VANILLA_TEXTURE,
            dstride,
            dd.MODL_FLAG,
            {dstride: dd.vanilla_buffer(stream)},
            *dd.vertices(dplan, place, dstride),
        )
    # Exact DDS byte size is fixed by (size, mips, fourcc): defer encoding t.dds() until a cell fits.
    atlas_w, atlas_h = opts.atlas_size or (width, height)
    fourcc_b = opts.atlas_format.encode()
    bpb = 8 if fourcc_b == b"DXT1" else 16
    dds_placeholder_len = 128
    dw, dh = atlas_w, atlas_h
    for n in range(mips):
        dds_placeholder_len += (dw // 4) * (dh // 4) * bpb
        if n + 1 < mips:
            dw, dh = dw // 2, dh // 2
            if dw < 4 or dh < 4:
                break
    dds_placeholder = bytes(dds_placeholder_len)
    replaced_occ = _replaced_display_occluders(cf.static, replaced_displays)
    has_stride32 = any(
        struct.unpack_from("<I", dm.current(stream, child(e, "VXHD")), 12)[0] == 32
        for e in original_children
        if e.tag == "VXCK"
    )
    use_decals = lights_template is not None and has_stride32

    def texturing(active_classifier=classifier):
        return dm.Texturing(
            car.folder,
            size=opts.atlas_size or (width, height),
            mips=mips,
            lod0=cf.lod0_atlases,
            classifier=active_classifier,
            families=families,
            weights=dict(atlas_weights),
            fourcc=opts.atlas_format.encode(),
            gloss_enabled=lights_template is not None,
            gloss_filter=gloss_filter,
            # No six-MACO limit in Driver.exe. Size the actual entry below
            # (research/cockpit.md #507, 150 vanilla and 1,480 stock cars,
            # research/spool-limits.md "Shared spool read buffer").
            gloss_max=None,
            atlases=atlases,
        )

    def build_pass(
        t_cur,
        current_secs,
        current_shell,
        lod_cur,
        shared_cur,
        host_left,
        cur_sky,
        shell_sky,
        decal_plan_cur,
        *,
        pass_log=log,
    ):
        drsp.children = list(original_children)
        child(texc, "DXTC").payload = dds_placeholder
        pass_layout, gloss, decal_mats, decal_tex_uids, decal_optics_order = _install_pass_materials(
            stream, drsp, texc, lights_template, t_cur, mats, seed, layout, decal_plan_cur
        )
        binding_cur = CockpitBinding(
            t_cur,
            mats,
            paint_uv,
            gloss,
            outside,
            flat_map=flat_map,
            shell_ids=active_shell_ids,
            decal_plan=decal_plan_cur,
            decal_materials=decal_mats,
        )
        if isinstance(host_left, glass.Donors):
            host_left.occluders = _cockpit_occluder_tris(
                current_secs, current_shell, lod_cur, place, binding_cur, shared_cur, decal_plan_cur
            )
        builder_cur = forza2dsf.Builder(resources.uid_prefix, counter=resources.counter, layout=pass_layout)
        cabin = _add_cockpit_geometry(
            builder_cur,
            current_secs,
            0,
            place,
            binding_cur,
            shared_cur,
            {**(glass_skin or {}), **popup_skin, "steering_wheel": wheel_skin},
            glass_links,
            host_left,
            cur_sky,
            bonnet_skin,
            bonnet_lid_owners,
        )
        if current_shell:
            cabin += _add_cockpit_geometry(
                builder_cur,
                current_shell,
                lod_cur,
                place,
                binding_cur,
                shared_cur,
                shell_skin,
                glass_links,
                host_left,
                shell_sky,
                bonnet_skin,
                bonnet_lid_owners,
            )
        n_subs = []
        for family, g in animated.items():
            verts, tris = _needle_mesh(
                family, g, cf.calibration.get(family), place, pass_layout[mats.needles][0], t_cur, atlases, needle_uvs
            )
            if tris:
                n_subs.append(builder_cur.add(mats.needles, verts, tris))
        d_report, d_templates = None, None
        if digital_pre is not None:
            dplan, d_dds, d_mat, d_tex, stride, d_flag, d_templates, verts, tris = digital_pre
            tex_uid, mat_uid = builder_cur.new_uid(), builder_cur.new_uid()
            drsp.children.append(dm.texture_entry(texc, d_dds, tex_uid))
            material = dm.retarget_material(stream, d_mat, {d_tex: tex_uid}, mat_uid)
            if dplan.tracks or dplan.report.get("tach"):
                from dsfforza.convert import dash_shader

                dash_shader.bind(stream, material, dplan.width, wipe=any(t.wipe for t in dplan.tracks))
            drsp.children.append(material)
            # The digital-dials shaders are drawn from the Volt's own buffer layout (no
            # normal): a buffer of their own, stride 16 (hosts 250 and 293 draw their
            # needles from that layout too, so they share it).
            builder_cur.layout[mat_uid] = (stride, d_flag)
            if tris:
                n_subs.append(builder_cur.add(mat_uid, verts, tris))
            d_report = {
                **cf.digital_displays,
                "quads": len(dplan.quads),
                "texture": [dplan.width, dplan.height],
                "material": mat_uid.hex(),
            }
        part_lods = {mats.cabin_part: {INTERIOR_MASK: cabin}}
        if mats.needle_part is not None:
            part_lods[mats.needle_part] = {INTERIOR_MASK: n_subs}
        else:
            part_lods[mats.cabin_part][INTERIOR_MASK] = cabin + n_subs
        if getattr(car, "scene", None) is not None:
            builder_cur.split_scene_draws(part_lods)
        forza2dsf.rebuild_drsp(stream, drsp, builder_cur, keep_host_materials=True, templates=d_templates)
        modl.payload = forza2dsf.rebuild_modl(host_modl, part_lods, optics_order=decal_optics_order or None)
        sz, rsz, over_cur, mips_skipped, final_decal_bytes = _fit_pass_decals(
            interior, mdxn, drsp, decal_tex_uids, opts, pass_log
        )
        return (
            builder_cur,
            sz,
            rsz,
            over_cur,
            d_report,
            binding_cur,
            n_subs,
            pass_layout,
            mips_skipped,
            final_decal_bytes,
        )

    shared_noglass = {**mats.shared, "glass": None}
    needle_tris = sum(len(carbin.sub_tri_array(sub)) for g in animated.values() for sub in g.rest.subsections)
    attempts = []
    chase_sky = None
    chase_current = chase_whole
    flats, swatches = {}, {}
    digital_report = None
    win_decal_plan = None
    win_mips_skipped: dict[str, int] = {}
    win_decal_bytes: dict[str, int] | None = None
    for idx, (cell, lod) in enumerate(ladder):
        is_last = idx == len(ladder) - 1
        current = [decimate_section(s, cell) for s in sections] if cell > 0 else sections
        cur_shell = [decimate_section(s, cell, lod=lod) for s in shell] if (cell > 0 and shell and lod) else shell
        chase_current = [decimate_section(s, cell) for s in chase_whole] if cell > 0 else chase_whole
        active_shell_ids.clear()
        active_shell_ids.update(id(s) for s in cur_shell)
        decal_plan = None
        if use_decals:
            decal_plan = plan_cockpit_decals(
                car.folder,
                (*current, *chase_current),
                atlases=atlases,
                classifier=classifier,
                outside=outside,
                settings=car_settings,
                factory_livery=getattr(car, "factory_livery", False),
                lod0=cf.lod0_atlases,
                shell=cur_shell,
                shell_lod=lod,
                base_textures=base_textures,
                shared_textures=shared_decal_uids,
            )
        active_classifier = (
            _decal_skip_classifier(classifier, decal_plan.routed_keys)
            if decal_plan is not None and decal_plan.routed_keys
            else classifier
        )
        # Planned for the head view alone: the chase cabin maps into those regions or draws
        # flat (chase.chase_flats) and resolves its swatches (chase.chase_swatches), so it
        # never costs the cockpit view resolution.
        t = texturing(active_classifier)
        t.plan(current, {0}, extra_solids=needle_colours, pack=is_last)
        if "skipped" in cf.digital_displays:
            log(f"digital displays: not drawn ({cf.digital_displays['skipped']})")
        # An oversized no-glass probe rules out this cell only if no gloss pair can
        # merge. Otherwise measure the complete entry before sacrificing any copies.
        if not is_last and len(t.gloss_materials) < 2:
            mesh_tris = 0
            max_subs = len(animated) + (1 if digital_pre is not None else 0)
            for sec, target_lod in (*((s, 0) for s in current), *((s, lod) for s in cur_shell)):
                for sub in sec.subsections:
                    if sub.lod == target_lod:
                        nt = len(carbin.sub_tri_array(sub))
                        if nt:
                            mesh_tris += nt
                            # add_geometry splits a merged batch only when exceeding 0xFFFF - 3 vertices.
                            max_subs += 1 + (3 * nt) // (0xFFFF - 3)
            decal_tex_sizes = tuple(decal_plan.min_bytes.values()) if decal_plan is not None else ()
            decal_mat_count = len(decal_plan.materials) if decal_plan is not None else 0
            if decal_plan is not None:
                max_subs += sum(1 for r in decal_plan.routes.values() if not r.selected.all())
            probe_mdxn_upper, probe_read_upper = _probe_size_upper(
                stream,
                interior,
                mdxn,
                drsp,
                original_children,
                texc,
                dds_placeholder_len,
                modl,
                host_modl,
                layout,
                mats,
                lights_template,
                digital_pre,
                len(t.gloss_materials),
                mesh_tris,
                needle_tris,
                max_subs,
                decal_tex_sizes=decal_tex_sizes,
                decal_mat_count=decal_mat_count,
            )
            need_probe = probe_mdxn_upper > opts.mdxn_limit or (
                opts.read_limit is not None and probe_read_upper > opts.read_limit
            )
            if need_probe:
                p_builder, p_size, p_read, p_over, _, _, p_needles, _, _, _ = build_pass(
                    t,
                    current,
                    cur_shell,
                    lod,
                    shared_noglass,
                    None,
                    _zero_sky_map(current, 0),
                    _zero_sky_map(cur_shell, lod) if cur_shell else {},
                    decal_plan,
                    pass_log=lambda _msg: None,
                )
                if p_over:
                    attempts.append(
                        {
                            "decimate": cell,
                            "shell_lod": lod if cur_shell else None,
                            "mdxn": p_size,
                            "vehc_read": p_read,
                        }
                    )
                    vertex_bytes = sum(len(b) for b in p_builder.buffers.values())
                    log(
                        f"interior entry: {len(p_builder.subs)} submodels ({len(current)} cockpit sections, {len(cur_shell)} shell "
                        f"sections at LOD {lod}, {len(p_needles)} needles), {vertex_bytes // 1024} KiB vertices, "
                        f"{len(p_builder.indices)} indices, cluster cell {cell * 1000:.0f} mm: MDXN {p_size:#x}, "
                        f"VEHC read {p_read:#x} ({'; '.join(p_over)}, retrying)"
                    )
                    continue
        flats, swatches = {}, {}
        packed = is_last
        if chase_current:
            t, flats, swatches, packed = _plan_chase_solids(
                t,
                functools.partial(texturing, active_classifier),
                current,
                chase_current,
                needle_colours,
                packed=packed,
            )
        if not packed:
            t.solids = {}
            t._pack()
        cur_sky, shell_sky, chase_sky = _trace_cockpit_skies(
            current,
            cur_shell,
            lod,
            chase_current,
            cockpit_occluders=cockpit_occluders,
            apillar_occluders=apillar_occluders,
            popup_open_mats=popup_open_mats,
            popup_open_occluders=popup_open_occluders,
            kept_swap_up=kept_swap_up,
            swap_up_occluders=swap_up_occluders,
            want_chase=chase is not None,
        )
        while True:
            # Each pass consumes its own window donors. Rebuild from the original
            # DRSP so a merge also refits decals and remeasures aligned CHNK sizes.
            eye_dsf = place.point(getattr(cf, "camera", None) or cf.eye)
            host_left = host_glass.fresh(eye_dsf[2])
            if isinstance(host_left, glass.Donors):
                host_left.eye_dsf = tuple(float(c) for c in eye_dsf)
            (
                builder,
                size,
                read_size,
                over,
                digital_report,
                binding,
                needle_subs,
                win_layout,
                win_mips_skipped,
                win_decal_bytes,
            ) = build_pass(t, current, cur_shell, lod, mats.shared, host_left, cur_sky, shell_sky, decal_plan)
            if not over or len(t.gloss_materials) < 2:
                break
            log(f"interior gloss: {'; '.join(over)}, merging closest pair of {len(t.gloss_materials)}")
            t.merge_closest_gloss()
        win_decal_plan = decal_plan
        attempts.append(
            {"decimate": cell, "shell_lod": lod if cur_shell else None, "mdxn": size, "vehc_read": read_size}
        )
        vertex_bytes = sum(len(b) for b in builder.buffers.values())
        log(
            f"interior entry: {len(builder.subs)} submodels ({len(current)} cockpit sections, {len(cur_shell)} shell "
            f"sections at LOD {lod}, {len(needle_subs)} needles), {vertex_bytes // 1024} KiB vertices, "
            f"{len(builder.indices)} indices, cluster cell {cell * 1000:.0f} mm: MDXN {size:#x}, "
            f"VEHC read {read_size:#x}" + (f" ({'; '.join(over)}, retrying)" if over else "")
        )
        if not over:
            break
    layout.update(win_layout)
    child(texc, "DXTC").payload = t.dds(template=host_dds)
    if chase is not None:
        from dsfforza.convert.cockpit.chase import ChaseBinding

        chase.sections = chase_current
        chase.sky_occluders = (*cockpit_occluders, *replaced_occ)
        if chase_sky is not None:
            chase.sky_map = forza2dsf.body_skies_refine(
                chase_current,
                0,
                base_sky=chase_sky,
                base_occluders=cockpit_occluders,
                extra_occluders=replaced_occ,
            )
        chase._lazy_cell = cell
        chase.binding, chase.shared = ChaseBinding(binding, flats, swatches), mats.shared
        chase.binding.decals = binding.decals
        chase.report["flat_subsections"] = sum(1 for k in flats if isinstance(k, int))
        chase.report["swatch_subsections"] = sum(1 for k in swatches if isinstance(k, int))
        chase.layout = dict(layout)
    log(f"interior atlas: {t.summary()}")
    decal_report = (
        win_decal_plan.report(win_mips_skipped, win_decal_bytes)
        if win_decal_plan is not None and win_decal_plan.materials
        else None
    )
    if decal_report is not None:
        log(
            "interior decals: "
            + ", ".join(f"{k} {v}" for k, v in sorted(decal_report["triangles"].items()))
            + " tris ("
            + ", ".join(f"{k} {v // 1024} KiB" for k, v in sorted(decal_report["bytes"].items()))
            + ")"
        )
    if t.gloss_materials:
        log(
            "interior gloss materials (intensity/power/reflection/fresnel power/bias): "
            + "; ".join(
                f"{n}: {m.intensity:g}/{m.power:g}/{m.reflection:g}/{m.fresnel_power:g}/{m.bias:g}"
                for n, m in enumerate(t.gloss_materials)
            )
            + " for "
            + ", ".join(f"{k} {sum(v.values())}" for k, v in sorted(t.gloss_report.items()))
        )
    glass_windows = getattr(builder, "interior_glass", {})
    log(
        "interior glass: "
        + ", ".join(
            f"{g} s9 {w['s9']} {w['surface_m2']} m2"
            + (
                f", set of vanilla {w.get('donor_car')} window {w['host_window']} (moved {w.get('donor_rms_mm')} mm RMS): "
                f"{w['crack_triangles']} crack, {w['shard_triangles']} shard triangles"
                if "host_window" in w
                else ""
            )
            for g, w in sorted(glass_windows.items())
        )
    )
    popup_report = {
        s.name: {
            "slot": popup_map[s.name].slot,
            "model": popup_map[s.name].model,
            "triangles": sum(len(sub.triangles()) for sub in s.subsections if sub.lod == 0),
        }
        for s in current
        if s.name in popup_names
    }
    for s in cur_shell:
        if s.name in shell_popup_names:
            popup_report[s.name] = {
                "slot": popup_map[s.name].slot,
                "model": popup_map[s.name].model,
                "triangles": sum(len(sub.triangles()) for sub in s.subsections if sub.lod == lod),
            }
    swap_report = _popup_swap_report(cf, current, swap_down_names, kept_swap_up)
    return {
        "glass_windows": glass_windows,
        "submodels": len(builder.subs),
        **({"_dial": builder.dial_trace} if builder.dial_trace else {}),
        "vertex_bytes": vertex_bytes,
        "indices": len(builder.indices),
        "cockpit_sections": names,
        "shell_sections": len(shell),
        "needles": sorted(animated),
        "parked_needles": sorted(f for f in cf.needles if f not in animated),
        "digital_triangles": cf.digital,
        "display_face_triangles": cf.display_faces,
        **({"no_host_gauge": cf.unturned} if cf.unturned else {}),
        **({"digital_displays": digital_report} if digital_report else {}),
        **({"popup_lamps": popup_report} if popup_report else {}),
        **({"popup_swap": swap_report} if swap_report else {}),
        "atlas": t.summary(),
        **({"decals": decal_report} if decal_report is not None else {}),
        **({"gloss": {k: sum(v.values()) for k, v in t.gloss_report.items()}} if t.gloss_materials else {}),
        "chrome_triangles": sum(
            b.index_count // 3 for b in builder.subs if b.material in {mats.shared["chrome"], forza2dsf.CHROME}
        ),
        "visibility": culled_report,
        "attempts": attempts,
        "decimate": attempts[-1]["decimate"],
        "shell_lod": attempts[-1]["shell_lod"],
    }
