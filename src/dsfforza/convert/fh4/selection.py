"""Select exterior and driver draws, including transparent and textured interior details."""

from __future__ import annotations

import math
from copy import copy

import numpy as np

from dsfforza.convert import fh4_lamps, paint

from . import materials
from .materials import (
    BANNER_BASE,
    BANNER_DIFFUSE,
    BANNER_FORCE_COVERAGE,  # noqa: F401
    BANNER_MASK,  # noqa: F401
    BANNER_OPACITY,  # noqa: F401
    BANNER_USE_MASK,  # noqa: F401
    COCKPIT,
    EDGE_GLASS,
    EXTERIOR,
    GLASS_TINT,
    LOD0,
    OPACITY,
    PANE_SHADERS,
    PANELS,
    WINDSCREEN_LIVERY,
    blended_banner,
    clear_window_view,
    opaque_banner,
    pane_position,
)

# Preserve the pane names understood by glass.slot_for without changing the
# exterior damage plan. Mid and rear door windows need independent UV frames.
DRIVER_PANELS = {
    **PANELS,
    "glasslm": "glassLM",
    "glassrm": "glassRM",
    "glasslr": "glassLR",
    "glassrr": "glassRR",
    "glasst": "glassT",
}


def insert_panels(parts, panes):
    # A clear insert and the main glass on its door share one shatter
    # frame. Find the positions before reading either side of the pane.
    panels = {}
    for kind, model, mask, *_ in parts:
        if kind not in ("Windows", "InteriorWindows"):
            continue
        for _, part, mat, _, _ in selected_meshes(kind, model, mask, panes):
            shader = mat.params.shader_name
            if clear_window_view(kind, mat) or (
                kind == "InteriorWindows" and shader == "int_gls_ch2glossopacityemissive"
            ):
                pos = pane_position(part, shader)
                if pos in ("glasslf", "glassrf", "glasslm", "glassrm", "glassc"):
                    panels[pos] = DRIVER_PANELS.get(pos, "glassC") + "_fh4"
    return panels


# Keep the public FH4 signature shared with exterior hood instruments.
CLEAR_GAUGE_GLASS = materials.CLEAR_GAUGE_GLASS

# gls_ch2glossopacityemissive CBMP bytes 0, 16, 20, 24 and 28 in pass 0x3c.
# In gls_ch2glossopacityemissiveCarLightScenario.pc.pso (L535-544, L2616-2620),
# CB0[0][0].xyz is tint, CB0[0][1].y is opacity (0.02), and CB0[0][1].z is the
# shatter threshold (0.5 -> undamaged r1.w=0.02, o1.xyz=(1-0.02)*tint*(1-F)).
# CB0[0][2..3] are unread in the CarLightScenario PS (#1029).
CLEAR_GAUGE_GLASS_CH2 = {
    GLASS_TINT: (1.0, 1.0, 1.0, 1.0),
    1087173465: 0.25,
    3255745165: float(np.float32(0.02)),
    4193360806: 0.5,
    2807857874: 1.0,
}


# int_gls_ch1glossopacityemissive CBMP bytes 68, 112, 116, 120 and
# TXMP t18 with tiling at byte 56 (research/fh4-lenses.md, #1373).
CLUSTER_OPACITY = 3255745165
CLUSTER_OPACITY_MAP = 1870311506
CLUSTER_NORMAL_MAP = 1430086685
CLUSTER_GLOSS_MAP = 3103923862
CLUSTER_LIGHT = 1156339763
CLUSTER_LIGHT_TILING = 763429556
DEFAULT_LIGHT = "game:/media/_library/textures/swatches/defaultch1_lite_562303fa-94b9-44d0-aa78-7cdd8845774c.swatchbin"


def _black_cluster_sample(params, model, mesh):
    # Even with emission enabled, both controller paths multiply the t18
    # sample. Verify the entire UV0 range, not just one vertex or the slot.
    path = getattr(params.get(CLUSTER_LIGHT), "path", None)
    if not isinstance(path, str) or path.replace("\\", "/").casefold() != DEFAULT_LIGHT:
        return False
    if getattr(params.get(CLUSTER_LIGHT_TILING), "value", None) != (1, 1):
        return False
    if not getattr(mesh, "uv_transforms", None) or not getattr(model, "vertex_layouts", None):
        return False
    layout = model.vertex_layouts[mesh.vertex_layout_id]
    if getattr(layout.elements.get("TEXCOORD0"), "format", None) != 35:  # R16G16_UNORM
        return False
    # VS o0.xy = UV0 * scale + offset. The shared 256² BC7 map is black
    # across rows 0..26. Stay between texel centres for bilinear filtering
    # and require the whole draw to span at most one base texel per axis.
    (u, du), (v, dv) = mesh.uv_transforms[0]
    return 0 <= u <= u + du <= 1 and du <= 1 / 256 and 0 <= dv <= 1 / 256 and 0.5 / 256 <= v <= v + dv <= 26.5 / 256


def _clear_ch1_cover(params, source):
    opacity = getattr(params.get(CLUSTER_OPACITY), "value", None)
    if not isinstance(opacity, float) or not 0 <= opacity < 1:
        return False
    if getattr(params.get(GLASS_TINT), "value", None) != (1, 1, 1, 1):
        return False
    if not all(
        getattr(params.get(key), "value", None) is False
        for key in (CLUSTER_OPACITY_MAP, CLUSTER_NORMAL_MAP, CLUSTER_GLOSS_MAP)
    ):
        return False
    enabled = getattr(params.get(fh4_lamps.EMISSIVE_ENABLED), "value", None)
    return enabled is False or (enabled is True and _black_cluster_sample(params, *source))


def _clear_gauge_glass(mat, render_pass: int | None, *, named, source) -> bool:
    shader = mat.params.shader_name
    params = mat.params.parameters
    if render_pass == 0x1C and shader == "int_gls_ch1glossopacityemissive":
        # Neutral CH1 glass also occurs on opaque bezels and moving controls.
        return named and source is not None and _fixed_instrument_cover(source) and _clear_ch1_cover(params, source)
    if render_pass == 0x3C and shader == "gls_ch2glossopacityemissive":
        return all(
            key in params and getattr(params[key], "value", None) == value
            for key, value in CLEAR_GAUGE_GLASS_CH2.items()
        )
    return materials.clear_simple_gauge_glass(mat, render_pass)


def _fixed_instrument_cover(source):
    # Only a rigid root draw can use the chassis link. The same clear
    # material occurs on moving steering wheels and shifters (fh4-lenses.md).
    model, mesh = source
    bones = model.skeleton.bones
    return (
        not mesh.skinning_elements_count
        and not mesh.morph_weights_count
        and 0 <= mesh.bone_index < len(bones)
        and bones[mesh.bone_index].name == "root"
    )


def driver_binding(kind, part, mat, name, tech, *, render_pass=None, source=None):
    named = (kind, part) in (("Gauges", "glassgaugecluster"), ("Dash", "glassgaugepod"))
    if (
        tech == "interior"
        and kind in ("Dash", "Gauges", "CenterStack", "CenterConsole")
        and _clear_gauge_glass(mat, render_pass, named=named, source=source)
    ):
        # Preserve the named pair for pod/cluster deduplication. Other
        # instrument covers get their own glass section, never a window link.
        if named:
            return part + "_fh4", "glass"
        if name == "interior" and source is not None and _fixed_instrument_cover(source):
            return f"glass_{part}_fh4", "glass"
    if tech == "detail_glass_fh4" and materials.hood_gauge_cover(kind, part, mat, render_pass):
        # Keep the tach separate from body-mounted marker lenses (#1265).
        return f"glass_{part}_fh4", "glass"
    if tech == "detail_glass_fh4" or tech.startswith(fh4_lamps.EMITTING_LENS):
        # The native lens passes exist only outside. DSF's cockpit glass
        # recognises lamp covers by technique, glass_link by section name.
        # Keep mirror side-marker lenses on light_cover so glass_link never
        # links them to the windscreen (#1318).
        return ("light_cover" if name in ("body", "mirrorL", "mirrorR") else name), "glass"
    if kind in ("Windows", "InteriorWindows"):
        if name.endswith("_fh4"):
            return name, tech
        shader = mat.params.shader_name
        if shader in PANE_SHADERS or shader in EDGE_GLASS or clear_window_view(kind, mat):
            pos = pane_position(part, shader)
            return DRIVER_PANELS.get(pos, "window_" + pos), "frontwindow" if pos == "glassf" else "window"
        if kind == "InteriorWindows":
            return "window_trim", tech
    return name, tech


# ch1_alphablend CBMP, bytes 64 and 32 (research/fh4-glass.md).
HEATER_MASK_ENABLED = 3417561480
HEATER_TILING = 1334899531


# int_ch1_normdiffuseopacity CBMP bytes 0, 112, 116 and 132. With the
# constant colour branch, t16 uses HEATER_TILING at byte 72 (fh4-glass.md).
HEATER_COLOUR = 4111874494
HEATER_USE_DIFFUSE = 94634471
HEATER_ZERO_DIFFUSE = 2560295535
HEATER_USE_OPACITY = 2797540840


# int_ch1_normdiffuseopacityCarLightScenario.pc.pso, textured branch
# (research/fh4-glass.md, "Shift patterns"). t17 supplies all four channels.
SHIFT_DIFFUSE = 3165326196
SHIFT_TILING = 142355561


def shift_pattern_path(mesh, mat):
    if getattr(mat.params, "shader_name", None) != "int_ch1_normdiffuseopacity" or mesh.render_pass != 0x38:
        return None
    fields = mat.params.parameters
    path = getattr(fields.get(SHIFT_DIFFUSE), "path", None)
    if (
        isinstance(path, str)
        and path
        and path.replace("\\", "/").casefold().startswith("game:/media/cars/_library/textures/shiftpatterns/swatches/")
        and getattr(fields.get(HEATER_USE_DIFFUSE), "value", None) is True
        and getattr(fields.get(HEATER_ZERO_DIFFUSE), "value", None) is False
        and getattr(fields.get(HEATER_USE_OPACITY), "value", None) is True
        and getattr(fields.get(SHIFT_TILING), "value", None) == (1, 1)
    ):
        return path
    return None


def _positive_tiling(value) -> tuple[float, float] | None:
    """Validate a finite positive non-bool 2-component UV scale."""
    if isinstance(value, np.ndarray):
        if value.ndim != 1 or len(value) != 2 or value.dtype == np.bool_:
            return None
        items = value.tolist()
    elif isinstance(value, (tuple, list)) and len(value) == 2:
        items = value
    else:
        return None
    out = []
    for item in items:
        if isinstance(item, (bool, np.bool_)) or not isinstance(item, (int, float, np.integer, np.floating)):
            return None
        num = float(item)
        if not math.isfinite(num) or num <= 0.0:
            return None
        out.append(num)
    return out[0], out[1]


def interior_label_binding(mesh, mat) -> tuple[str, tuple[float, float]] | None:
    """Active t17 RGBA branch of int_ch1_normdiffuseopacity (pass 0x38, #1223).

    Confirmed-static CarLightScenario.pc.pso branch (94634471=True,
    2560295535=False, 2797540840=True, t17=3165326196, scale=142355561),
    excluding the legacy shift_pattern_path subset.
    """
    rp = getattr(mesh, "render_pass", None)
    if (
        getattr(mat, "primary_paint", False)
        or getattr(getattr(mat, "params", None), "shader_name", None) != "int_ch1_normdiffuseopacity"
        or isinstance(rp, bool)
        or rp != 0x38
    ):
        return None
    fields = getattr(mat.params, "parameters", None)
    if not isinstance(fields, dict):
        return None
    if (
        getattr(fields.get(HEATER_USE_DIFFUSE), "value", None) is not True
        or getattr(fields.get(HEATER_ZERO_DIFFUSE), "value", None) is not False
        or getattr(fields.get(HEATER_USE_OPACITY), "value", None) is not True
    ):
        return None
    path = getattr(fields.get(SHIFT_DIFFUSE), "path", None)
    if not isinstance(path, str) or not path:
        return None
    tiling = _positive_tiling(getattr(fields.get(SHIFT_TILING), "value", None))
    if tiling is None or shift_pattern_path(mesh, mat) is not None:
        return None
    return path, tiling


def cutout_heater(part, mesh, mat):
    """Rear 0x38 wires with a separate opacity texture and diffuse swatch."""
    if mat.params.shader_name != "int_ch1_normdiffuseopacity" or part not in ("glassr", "glassrint"):
        return False
    fields = mat.params.parameters
    return (
        mesh.render_pass == 0x38
        and "defrostlines_" in (getattr(fields.get(OPACITY), "path", None) or "").lower()
        and getattr(fields.get(HEATER_COLOUR), "value", None) is not None
        and getattr(fields.get(HEATER_USE_DIFFUSE), "value", None) is False
        and getattr(fields.get(HEATER_ZERO_DIFFUSE), "value", None) is False
        and getattr(fields.get(HEATER_USE_OPACITY), "value", None) is True
        and getattr(fields.get(HEATER_TILING), "value", None) is not None
    )


def heater_binding(part, mat):
    """The rear heater draw exists even when the shader bypasses the texture."""
    if part in ("glassr", "glassrint") and mat.params.shader_name == "ch1_alphablend":
        opacity = mat.params.parameters.get(OPACITY)
        if opacity and "defrostlines_" in opacity.path.lower():
            return opacity
    return None


def heater_mask(part, mat):
    """Only plan and sample the texture on the enabled ch1_alphablend branch."""
    opacity = heater_binding(part, mat)
    if opacity is None:
        return None
    params = mat.params.parameters
    enabled = getattr(params.get(HEATER_MASK_ENABLED), "value", None)
    if enabled is None:
        raise ValueError(f"{mat.name} missing FH4 heater mask switch {HEATER_MASK_ENABLED}")
    if not enabled:
        return None  # The shader uses constant opacity 1 without reading UVs or tiling.
    if getattr(params.get(HEATER_TILING), "value", None) is None:
        raise ValueError(f"{mat.name} missing FH4 heater tiling {HEATER_TILING}")
    return opacity


_DEFROST_SLOT_TOKENS = ("defrost", "deforst", "deforosline", "derfrost")


def defroster_overlay(kind, part, mesh, mat) -> bool:
    """Non-glass FH4 defroster grid overlay on breakable window panes.

    Driver.exe 1.04 non-glass shaders (GLOBAL_Chassis, FORZA_Decal_*) ignore
    g_v4PerPanelData[s9.byte1].y when glass shatters, leaving separate defroster
    meshes floating in midair. Vanilla DSF's GLOBAL_Glass rear slot already renders
    native breakable defroster wires that vanish automatically on shatter.
    """
    if kind not in ("Windows", "InteriorWindows"):
        return False
    params = getattr(mat, "params", None)
    shader = getattr(params, "shader_name", None)
    if shader == "ch1_alphablend":
        fields = getattr(params, "parameters", None)
        opacity = fields.get(OPACITY) if isinstance(fields, dict) else None
        path = getattr(opacity, "path", None)
        if isinstance(path, str) and "defrostlines_" in path.lower():
            return True
        name = getattr(mat, "name", None)
        if isinstance(name, str):
            slot = name.lower().split("|")[0]
            return any(tok in slot for tok in _DEFROST_SLOT_TOKENS)
        return False
    if shader == "int_ch1_normdiffuseopacity" and isinstance(getattr(params, "parameters", None), dict):
        return cutout_heater(part, mesh, mat)
    return False


def banner_colour(sheets, fields, uv):
    """Resolve a constant UV0 with zero derivatives. Never flatten varying artwork."""
    if not np.all(uv == uv[0]):
        return None
    src = sheets.texture(fields[BANNER_DIFFUSE].path)
    if src.mode != "RGBA" or "gamma" not in src.info:
        return None
    u, v = uv[0]
    xy = np.array([u, 1 - v]) * src.size - 0.5
    x, y = np.floor(xy).astype(int)
    if not (0 <= x < src.width - 1 and 0 <= y < src.height - 1):
        return None
    # The shader mixes linear diffuse RGB over the base using diffuse alpha.
    # s12 is material-bound. Require point and bilinear to agree at DSF precision.
    texels = np.asarray(src.crop((x, y, x + 2, y + 2)), dtype=float) / 255
    texels[:, :, :3] = np.vectorize(paint.srgb_to_linear)(texels[:, :, :3])
    base = np.asarray(fields[BANNER_BASE].value[:3])

    def mix(sample):
        rgb = base + sample[3] * (sample[:3] - base)
        return tuple(round(paint.linear_to_srgb(c) * 255) for c in rgb)

    fx, fy = xy - (x, y)
    point = mix(texels[int(fy >= 0.5), int(fx >= 0.5)])
    linear = mix(np.einsum("i,j,ijc->c", [1 - fy, fy], [1 - fx, fx], texels))
    return point if point == linear else None


def driver_draw(kind, part, mesh, mat, panes):
    """Keep a single pane for DSF and only supported inside window passes."""
    shader = getattr(getattr(mat, "params", None), "shader_name", None)
    if kind not in ("Windows", "InteriorWindows"):
        return blended_banner(mat) if shader == WINDSCREEN_LIVERY else True
    if shader == WINDSCREEN_LIVERY:
        return kind == "InteriorWindows" and (opaque_banner(mat) or blended_banner(mat))
    if shader in PANE_SHADERS:
        if kind == "InteriorWindows" and shader == "car_windsheild_lego":
            return False
        return kind == "InteriorWindows" or pane_position(part, shader) not in panes
    if face := clear_window_view(kind, mat):
        return face == COCKPIT
    if shader in EDGE_GLASS or shader == "carmirrors":
        return True
    # Both attachments carry masked and transparent overlays. A 0x11
    # opaque base can also have "livery" in its name (fh4-glass.md).
    if mesh.render_pass == 0x11:
        return not part.endswith("tircockpit")
    # The paired 0x38 wires face opposite ways. Windows can also have
    # the cockpit bit set, but only glassrint faces the driver.
    if kind == "InteriorWindows" and part == "glassrint" and cutout_heater(part, mesh, mat):
        return True
    return heater_binding(part, mat) is not None


def _draw_material(kind, part, model, mat):
    # Sheets.uv receives the material but not the mesh. Give the cover a
    # stable identity across planning and geometry if the same MATI is also
    # used as an inner diffuser. Both bindings share the source parameters.
    params = getattr(mat, "params", None)
    if getattr(params, "shader_name", None) in fh4_lamps.ILLUMINATING_GLASS and fh4_lamps.cover_function(
        kind, part, params
    ):
        lenses = vars(model).setdefault("_dsff_lens_materials", {})
        if id(mat) not in lenses:
            lenses[id(mat)] = copy(mat)
        return lenses[id(mat)]
    return mat


def selected_meshes(kind, model, mask, panes):
    """Use the same view, pass and LOD selection for sheet planning and geometry."""
    for mesh in model.meshes:
        if (
            mesh.material_id < 0
            or not mesh.render_pass & 16
            or (kind in ("Wheels", "TireCompound") and mesh.render_pass & 4)
        ):
            continue
        lods, driver = view_lods(kind, getattr(model, "draw_groups", EXTERIOR), mesh.levels_of_detail & mask)
        part = mesh.name.split("_")[0].strip().lower()
        # The same lamp and housing normally live in Plate, which DSF replaces.
        # Some SecondaryLights models embed them beside rear chrome (research/plates.md, #958).
        if kind == "SecondaryLights" and part == "platelightus":
            continue
        mat = model.materials[mesh.material_id]
        if lods and clear_window_view(kind, mat) == COCKPIT:
            lods = []
        if lods and getattr(getattr(mat, "params", None), "shader_name", None) == WINDSCREEN_LIVERY:
            lods = []
        driver = driver and driver_draw(kind, part, mesh, mat, panes)
        if lods or driver:
            yield mesh, part, _draw_material(kind, part, model, mat), lods, driver


def view_lods(kind, groups, mask):
    """The driving views share one source detail level, not one parts list."""
    exterior = exterior_lods(mask) if groups & EXTERIOR and kind != "InteriorWindows" else []
    return exterior, bool(groups & COCKPIT and mask & LOD0)


def exterior_lods(mask):
    # The closest exterior uses FH4 LOD0. The other four use matching
    # numbered coarser LODs. Count only those same draws when packing art.
    return [lod for lod in (1, 2, 3, 4, 5) if mask & (2 << (0 if lod == 1 else lod))]
