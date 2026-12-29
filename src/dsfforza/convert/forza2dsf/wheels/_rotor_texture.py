"""Rotor texture sampling and shader-derived swatch selection."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

import numpy as np

from ._materials import ROTOR_DISC, ROTOR_TYRE_SWATCHES

# Exact half-sheet quad area (0.5 minus one 16-bit UV quantisation step): the 12 FH1 8-tri
# traffic placeholder pyramids cover half the [0, 1]^2 exterior atlas per triangle (area = 0.50),
# whereas every real Forza rotor (1,399 axles) has >= 180 triangles and max UV area <= 0.010985.
_ROTOR_HALF_ATLAS_AREA = 0.5 - 1.0 / 65535.0
_ROTOR_LUMA = np.array([0.2126, 0.7152, 0.0722])
# Confirmed-static/runtime outdoor sun & specular luminance constants (research/paint-re.md
# sections 2 & 7; GPCH 104 TYRE_SPECULAR_POWER = 30.0):
#   DSF ClearDay s_LightDirectionalColour = (3, 2.923, 2.554) -> D_sun = 2.9127284
#   DSF ClearDay s_LightSpecularColour = (40, 39.125, 30.194) -> D_spec = 38.6662068
#   Forza outdoor sun shDirectionalColour luma = 0.60 (FH1 15:00 0.6006, FM4 24 tracks median 0.6000)
_DSF_SUN_LUM = float(np.array([3.0, 2.923, 2.554]) @ _ROTOR_LUMA)
_DSF_SPEC_LUM = float(np.array([40.0, 39.125, 30.194]) @ _ROTOR_LUMA)
_DSF_TYRE_SPEC_POWER = 30.0
_FORZA_SUN_LUM = 0.60
# Normal.xml <rotor><SpecularColor r="1" g="0.95" b="0.8"/> (before CPU sRGB-to-linear upload).
_ROTOR_DEFAULT_SPEC_RGB = (1.0, 0.95, 0.8)
_ROTOR_XML_BLOCK = re.compile(r"<rotor\b[^>]*>(.*?)</rotor>", re.IGNORECASE | re.DOTALL)
_ROTOR_XML_TAG = re.compile(r"<\s*([A-Za-z_]\w*)([^<>]*)/?>")
_ROTOR_XML_ATTR = re.compile(r'([A-Za-z_]\w*)\s*=\s*"([^"]*)"')
_ROTOR_SWATCH_NAMES = tuple(name for name, _, _, _ in ROTOR_TYRE_SWATCHES)
_ROTOR_SWATCH_D = np.array(
    [
        (r / 255.0) / 12.92 if (r / 255.0) <= 0.04045 else ((r / 255.0 + 0.055) / 1.055) ** 2.4
        for _, _, r, _ in ROTOR_TYRE_SWATCHES
    ],
    dtype=np.float64,
)
_ROTOR_SWATCH_G = np.array(
    [
        (g / 255.0) / 12.92 if (g / 255.0) <= 0.04045 else ((g / 255.0 + 0.055) / 1.055) ** 2.4
        for _, _, _, g in ROTOR_TYRE_SWATCHES
    ],
    dtype=np.float64,
)


def _pwl_gamma_to_linear(u8: np.ndarray) -> np.ndarray:
    """Xbox 360 Xenos piecewise-linear gamma decode (PWLGammaToLinear, research/forza-lenses-re.md
    section 1, tools/re/forza_lens.py:56): nodamage_LOD0.xds and shared/rotor0.xds fetch constants
    set sign_x/y/z = 3 (gamma) and sign_w = 0."""
    g = np.clip(u8.astype(np.float64) / 255.0, 0.0, 1.0)
    scale = np.where(
        g >= 192.0 / 255.0,
        8.0 / 1024.0,
        np.where(g >= 96.0 / 255.0, 4.0 / 1024.0, np.where(g >= 64.0 / 255.0, 2.0 / 1024.0, 1.0 / 1024.0)),
    )
    offset = np.where(
        g >= 192.0 / 255.0,
        -1024.0,
        np.where(g >= 96.0 / 255.0, -256.0, np.where(g >= 64.0 / 255.0, -64.0, 0.0)),
    )
    v = g * (255.0 * 1024.0 * scale) + offset
    v = v + np.trunc(v * scale)
    return v / 1023.0


def _srgb_scalar_to_linear(c: float) -> float:
    """CPU sRGB-to-linear transfer Forza applies to float4 ShaderSettings RGB before upload
    (research/forza-lenses-re.md section 7: FH1 0x8244d220, FM4 0x82346b90)."""
    c = max(0.0, c)
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rotor_shader_params(car_dir: Path, *, is_fm4: bool) -> tuple[float, float, float, float]:
    """Read unclamped <rotor> PaintScale, SpecularAmount, SpecularPower, and CPU-linearised
    SpecularColor Rec.709 luminance from car ShaderSettings.xml over Normal.xml defaults."""
    paint_scale = 1.0 if is_fm4 else 0.6
    spec_amount = 0.9 if is_fm4 else 2.0
    spec_power = 10.0
    spec_rgb = _ROTOR_DEFAULT_SPEC_RGB
    for name in ("ShaderSettings.xml", "shadersettings.xml"):
        path = car_dir / name
        if path.is_file():
            text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="latin-1", errors="replace"), flags=re.DOTALL)
            for block in _ROTOR_XML_BLOCK.finditer(text):
                for tag_m in _ROTOR_XML_TAG.finditer(block.group(1)):
                    tag = tag_m.group(1).lower()
                    attrs = {k.lower(): v for k, v in _ROTOR_XML_ATTR.findall(tag_m.group(2))}
                    if tag == "paintscale" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            paint_scale = max(0.0, float(attrs["value"]))
                    elif tag == "specularamount" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            spec_amount = max(0.0, float(attrs["value"]))
                    elif tag == "specularpower" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            spec_power = max(0.0, float(attrs["value"]))
                    elif tag == "specularcolor" and {"r", "g", "b"} <= attrs.keys():
                        with contextlib.suppress(ValueError):
                            spec_rgb = (float(attrs["r"]), float(attrs["g"]), float(attrs["b"]))
            break
    spec_lin = np.array([_srgb_scalar_to_linear(c) for c in spec_rgb], dtype=np.float64)
    spec_col_lum = float(spec_lin @ _ROTOR_LUMA)
    return paint_scale, spec_amount, spec_power, spec_col_lum


def _pick_rotor_swatch(linear_luma: float, g_target_lin: float) -> str:
    """Closest mip0..mip3-clean GLOBAL_Tyre swatch to Forza's linear diffuse luminance,
    breaking equal-diffuse ties by closest gloss to Forza's specular flux."""
    d_err = np.abs(_ROTOR_SWATCH_D - linear_luma)
    cand = np.flatnonzero(d_err <= d_err.min() + 1e-9)
    best = int(cand[np.argmin(np.abs(_ROTOR_SWATCH_G[cand] - g_target_lin))])
    return _ROTOR_SWATCH_NAMES[best]


def _uv_charts(positions: list, uvs: list) -> list[list[int]]:
    """Partition triangle indices into Forza's authored UV charts: components connected by shared
    (3D position, UV0) vertex pairs."""
    n = len(positions)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    vmap: dict = {}
    for k, (ps, us) in enumerate(zip(positions, uvs, strict=True)):
        for p, u in zip(ps, us, strict=True):
            key = (p, u)
            prev = vmap.get(key)
            if prev is None:
                vmap[key] = k
            else:
                ra, rb = find(prev), find(k)
                if ra != rb:
                    parent[ra] = rb
    groups: dict[int, list[int]] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(k)
    return list(groups.values())


def _radial_two_level_split(
    idxs: list[int],
    tri_r: np.ndarray,
    tri_lf: np.ndarray,
    tri_area: np.ndarray,
    q_rad: float,
) -> tuple[list[int], list[int], float] | None:
    """Two-level least-squares radial partition of `idxs` in linear luminance `tri_lf` (separating
    distinct radii past one carbin int16 radial quantisation step `q_rad`). Returns None when all
    triangles share one radius or identical luminance."""
    r, y, w = tri_r[idxs], tri_lf[idxs], tri_area[idxs]
    w_tot = float(w.sum())
    if w_tot <= 0.0 or float(y.max() - y.min()) <= 0.0:
        return None
    order = np.argsort(r)
    rs, ys, ws = r[order], y[order], w[order]
    cw = np.cumsum(ws)
    cy = np.cumsum(ws * ys)
    valid = np.flatnonzero((rs[:-1] < rs[1:] - q_rad) & (cw[:-1] > 0.0) & (cw[:-1] < w_tot))
    if not len(valid):
        return None
    w0 = cw[valid]
    w1 = w_tot - w0
    m0 = cy[valid] / w0
    m1 = (cy[-1] - cy[valid]) / w1
    bcv = (w0 * w1 / (w_tot * w_tot)) * (m0 - m1) ** 2
    best = int(np.argmax(bcv))
    if float(bcv[best]) <= 0.0:
        return None
    cut = int(valid[best]) + 1
    r_cut = 0.5 * (float(rs[cut - 1]) + float(rs[cut]))
    return [idxs[int(i)] for i in order[:cut]], [idxs[int(i)] for i in order[cut:]], r_cut


def _is_rotor_placeholder(triangles: list, uvs: list) -> bool:
    """Turn 10's 8-triangle exporter placeholder pyramid spanning the full [0, 1]^2 UV square
    (12 FH1 traffic cars, 24 axles: identical to the traffic caliper pyramids rejected by
    calipers._has_geometry; all 1,399 real Forza rotors have >= 180 triangles and max triangle
    UV area <= 0.010985)."""
    if len(triangles) != 8 or len(uvs) != 8:
        return False
    uv_arr = np.asarray(uvs, dtype=np.float64)
    eps = 1.0 / 65535.0
    if not (np.all(uv_arr.min(axis=(0, 1)) <= eps) and np.all(uv_arr.max(axis=(0, 1)) >= 1.0 - eps)):
        return False
    du1 = uv_arr[:, 1, 0] - uv_arr[:, 0, 0]
    dv1 = uv_arr[:, 1, 1] - uv_arr[:, 0, 1]
    du2 = uv_arr[:, 2, 0] - uv_arr[:, 0, 0]
    dv2 = uv_arr[:, 2, 1] - uv_arr[:, 0, 1]
    return float((0.5 * np.abs(du1 * dv2 - du2 * dv1)).max()) >= _ROTOR_HALF_ATLAS_AREA


def _sample_rotor_texture(
    triangles: list,
    uvs: list,
    car_dir: Path | None,
    version: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float] | None:
    """Sample Forza's nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c) through Xenos
    piecewise-linear gamma (`sign_xyz = 3`) and the `rotor` pixel shader (FH1 0xe10c8, FM4
    0x41178). Returns (tri_lf, tri_r, tri_area, tri_area_yz, g_rotor) or None when no valid car
    rotor texture is present."""
    if car_dir is None or not uvs:
        return None
    from dsfforza.convert import forza_materials as fm

    try:
        tex_path = fm.texture_path(Path(car_dir), fm.NODAMAGE, lod0=True)
    except FileNotFoundError:
        return None
    if not tex_path.is_file() or not tex_path.name.lower().endswith("_lod0.xds"):
        return None
    uv_arr = np.asarray(uvs, dtype=np.float64)
    # Reject unmapped full-atlas meshes whose triangles cover half the unit exterior sheet
    # (area >= 0.5 - 1/65535); all 1,399 real Forza rotors have max area <= 0.010985.
    du1 = uv_arr[:, 1, 0] - uv_arr[:, 0, 0]
    dv1 = uv_arr[:, 1, 1] - uv_arr[:, 0, 1]
    du2 = uv_arr[:, 2, 0] - uv_arr[:, 0, 0]
    dv2 = uv_arr[:, 2, 1] - uv_arr[:, 0, 1]
    if float((0.5 * np.abs(du1 * dv2 - du2 * dv1)).max()) >= _ROTOR_HALF_ATLAS_AREA:
        return None
    try:
        width, height, rgba = fm._decoded(tex_path)
    except (OSError, ValueError):
        return None
    img = np.frombuffer(rgba, dtype=np.uint8).reshape(height, width, 4)
    is_fm4 = version == 2  # carbin.SECTION_VERSIONS: 2 = FM4, 3 = FH1
    paint_scale, spec_amount, spec_power, spec_col_lum = _rotor_shader_params(Path(car_dir), is_fm4=is_fm4)
    # Hemispherical specular-to-sun-diffuse flux transfer from Forza `rotor` PS to DSF GLOBAL_Tyre
    # (GPCH 104 ClearDay D_sun / D_spec and TYRE_SPECULAR_POWER = 30.0).
    # FH1 0xe10c8 multiplies specular by c42.w (shDirectionalColourAndLum.w), which FH1 CPU computes
    # with Rec. 601 (0.299, 0.587, 0.114) at 0x82001110 (vmsum3fp128 @ 0x824363d0, upload @
    # 0x82436424): c42.w / Rec.709 sun luma cancels exactly for neutral light and within ~0.18% for
    # coloured 15:00 sunlight (0.601736 vs 0.600639, zero swatch changes). FM4 0x41178 omits c42.w,
    # so divide by FORZA_SUN_LUM = 0.60 (research/paint-re.md section 7).
    forza_spec_rel = (spec_amount / _FORZA_SUN_LUM if is_fm4 else spec_amount) * spec_col_lum / (spec_power + 1.0)
    g_rotor = forza_spec_rel * (_DSF_SUN_LUM / _DSF_SPEC_LUM) * (_DSF_TYRE_SPEC_POWER + 1.0)
    # Four interior barycentric samples per triangle: centroid + 3 half-to-vertex midpoints.
    bary = np.array([[1 / 3, 1 / 3, 1 / 3], [0.5, 0.25, 0.25], [0.25, 0.5, 0.25], [0.25, 0.25, 0.5]])
    samples = np.einsum("kc,ncd->nkd", bary, uv_arr)
    xs = np.clip(((samples[..., 0] % 1.0) * width).astype(np.int64), 0, width - 1)
    ys = np.clip(((samples[..., 1] % 1.0) * height).astype(np.int64), 0, height - 1)
    px = img[ys, xs, :3]
    lin_rgb = _pwl_gamma_to_linear(px).mean(axis=1) * paint_scale
    tri_lf = np.maximum(lin_rgb @ _ROTOR_LUMA, 0.0)
    pos_arr = np.asarray([ps for ps, _ in triangles], dtype=np.float64)
    e1 = pos_arr[:, 1] - pos_arr[:, 0]
    e2 = pos_arr[:, 2] - pos_arr[:, 0]
    tri_area = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    # Projected area onto the (y, z) disc plane (Area_3D * |n_x|): natural 2D measure r dr dtheta
    # for a radial step function L(r), giving zero weight to cylindrical rim/barrel walls.
    tri_area_yz = 0.5 * np.abs(e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1])
    cen = pos_arr.mean(axis=1)
    tri_r = np.hypot(cen[:, 1], cen[:, 2])
    return tri_lf, tri_r, tri_area, tri_area_yz, g_rotor


def _textured_roles(
    triangles: list,
    materials: list[str],
    uvs: list,
    tex: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float],
    q_rad: float,
) -> list[str]:
    """Derive GLOBAL_Tyre swatch roles per (Forza subsection, UV chart). All drawn race rotor
    subsections use the `rotor` shader's specular flux (FH1 0x82da03d0, FM4 0x828f9c30). When an
    entire non-drum rotor sits on one single UV chart (planar-projected hub+disc), split radially
    by two-level least-squares linear luminance over disc-plane projected area if the two halves
    map to distinct swatches."""
    tri_lf, tri_r, tri_area, tri_area_yz, g_rotor = tex

    def part_swatch(idxs: list[int]) -> str:
        w = tri_area[idxs]
        lf_mean = float(np.average(tri_lf[idxs], weights=w)) if w.sum() > 0.0 else float(tri_lf[idxs].mean())
        return _pick_rotor_swatch(lf_mean, g_rotor)

    by_mat: dict[str, list[int]] = {}
    for k, m in enumerate(materials):
        by_mat.setdefault(m, []).append(k)
    charts_all: list[tuple[str, list[int]]] = []
    for m, idxs in by_mat.items():
        for chart in _uv_charts([triangles[k][0] for k in idxs], [uvs[k] for k in idxs]):
            charts_all.append((m, [idxs[i] for i in chart]))

    roles = [ROTOR_DISC] * len(triangles)
    if len(charts_all) == 1 and charts_all[0][0].lower() != "drum":
        c_idxs = charts_all[0][1]
        radial_w = tri_area_yz if float(tri_area_yz[c_idxs].sum()) > 0.0 else tri_area
        split = _radial_two_level_split(c_idxs, tri_r, tri_lf, radial_w, q_rad)
        if split is not None:
            s0, s1 = part_swatch(split[0]), part_swatch(split[1])
            if s0 != s1:
                for k in split[0]:
                    roles[k] = s0
                for k in split[1]:
                    roles[k] = s1
                return roles
    for _, c_idxs in charts_all:
        swatch = part_swatch(c_idxs)
        for k in c_idxs:
            roles[k] = swatch
    return roles
