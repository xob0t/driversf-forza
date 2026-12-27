"""Quantise and assign gloss materials to textured trims and rims."""

from __future__ import annotations

import itertools
import math
import os
from dataclasses import dataclass

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import CHASSIS
from dsfforza.convert.dsf_materials.wheel import _srgb_decode, _srgb_decode_u8_lut, _srgb_encode

# --- gloss: Forza's specular and reflection on trims and rims ------------------------
#
# Forza adds a specular and a cube-map reflection to its trims and rims
# (fm.gloss_params; research/forza-materials.md, "Gloss"). The host Chassis material the
# atlas trims and rims draw with has almost none (g_hSpecularIntensity 0.03 x texel
# alpha, power 24, no reflection), the shared trim even less (0.01 x the shared
# texture's green). The host's Lights material, the vanilla cars' reflective one, runs a
# program (SSIC GPCH d3f06377, _LOD1: ef85326d) that draws the atlas RGB lit like the
# Chassis one plus
#     g_hSpecularIntensity x (R.V)^g_hSpecularPower x the sun's specular colour
#   + env x saturate(texel G x g_hReflectionAmount
#                    x max(g_fCubemapFresnelMin, (1 - N.V)^g_hFresnelPower + g_hReflectionFresnelBias))
#   + texel alpha x the colour of the vertex's lamp (semantic 9 byte 2; 0 = no lamp, none)
# so copies of it with their own parameters (GlossMaterial; installed next to the host's
# materials in the full and exterior entries, gloss_entries) draw Forza's terms: the
# specular unmasked like Forza's and with its power (Forza's is Phong too: the view's
# reflection vector, the one its cube map reads, dotted with the light, to
# SpecularPower), the reflection with Schlick's Fresnel (power 5, bias F0), divided by
# the texel's green that masks it.
GLOSS_PREFIX = "gloss"  # Texturing.material kinds "gloss0", "gloss1"...: GlossMaterial n
# TODO(fit, #796): derive the existing five-car daylight intensity conversion.
GLOSS_SPECULAR_SCALE = float(os.environ.get("DSFFORZA_GLOSS_SPEC", "0.01"))  # DSF intensity per Forza SpecularAmount
GLOSS_REFLECTION_SCALE = float(os.environ.get("DSFFORZA_GLOSS_REFL", "0.5"))  # DSF reflection per Forza's
# Forza's power over DSF's for the same highlight: 1, both are (R.V)^p. A ratio of 4
# (Forza taken as Blinn's (N.H)^p) made every lobe four times broader, and a flat black
# trim lit end to end in the sun (the Camaro ZL1 12's splitter).
GLOSS_POWER_RATIO = 1.0
GLOSS_POWER_RANGE = (4.0, 150.0)  # broader lobes light whole panels in the sun
GLOSS_INTENSITY_MAX = 0.0625  # some cars set SpecularAmount 12 (the Boss 429's plastic2)
GLOSS_GREEN_FLOOR = 16  # texel green the reflection amount is scaled for at least: regions (texels vary)
GLOSS_CELL_GREEN_FLOOR = 2  # ... and colour cells (one exact colour: the Cougar's scoop sides, 4)
GLOSS_REFLECTION_MAX = 16.0
GLOSS_MIN = 0.005  # specular intensity and reflection below this: none (both: no gloss material)
GLOSS_MAX_MATERIALS = 12  # full/exterior entries; more distinct ones merge into the nearest
# Grid steps (ratios) of the parameters: few distinct materials, a reflection within a
# factor of 2 of Forza's.
GLOSS_STEPS = {"intensity": 2.0, "power": 2**0.5, "reflection": 4.0}
CHROME_FRESNEL = (16.0, 1.0)  # (power, bias): chrome reflects alike at every angle
GLOSS_FRESNEL_POWER = 5.0


def _q(value: float, step: float = 2**0.5) -> float:
    """value rounded to a geometric grid (steps of `step`), 3 significant digits."""
    if value <= 0:
        return 0.0
    return float(f"{step ** math.floor(math.log(value, step) + 0.5):.3g}")


@dataclass(frozen=True, order=True)
class GlossMaterial:
    """The parameters of one copy of the host Lights material (see GLOSS_PREFIX)."""

    intensity: float  # g_hSpecularIntensity
    power: float  # g_hSpecularPower
    reflection: float  # g_hReflectionAmount
    fresnel_power: float  # g_hFresnelPower
    bias: float  # g_hReflectionFresnelBias

    def params(self) -> dict[str, float]:
        return {
            "g_hSpecularIntensity": self.intensity,
            "g_hSpecularPower": self.power,
            "g_hReflectionAmount": self.reflection,
            "g_hFresnelPower": self.fresnel_power,
            "g_hReflectionFresnelBias": self.bias,
        }


def gloss_material(g: fm.Gloss, green: float, floor: float = GLOSS_GREEN_FLOOR) -> GlossMaterial | None:
    """The DSF material for a Forza technique's gloss `g` on texels whose green averages
    `green` (0..255 sRGB, as drawn; at least `floor`); None when both terms are negligible.

    GPCH 155 (`Lights_LOD1`) and GPCH 130 (`Lights`) sample `g_samDiffuseMap` with
    `D3DSAMP_SRGBTEXTURE = 1` (confirmed-static: `Driver.exe` `0xbc017e` -> `0xbc3b2c`,
    `dwCaps = 0x409008 & 0x8000` on all 150/150 vanilla host chassis textures), so the
    shader multiplies `g_hReflectionAmount` by linear `_srgb_decode(tex.g)`."""
    specular = min(GLOSS_INTENSITY_MAX, GLOSS_SPECULAR_SCALE * g.specular)
    intensity = _q(specular, GLOSS_STEPS["intensity"]) if specular >= GLOSS_MIN else 0.0
    power = _q(min(GLOSS_POWER_RANGE[1], max(GLOSS_POWER_RANGE[0], g.power / GLOSS_POWER_RATIO)), GLOSS_STEPS["power"])
    reflection = GLOSS_REFLECTION_SCALE * g.reflection
    g_lin = float(_srgb_decode(np.array(min(255.0, max(green, floor)) / 255.0)))
    amount = _q(min(GLOSS_REFLECTION_MAX, reflection / g_lin), GLOSS_STEPS["reflection"])
    if not intensity and reflection < GLOSS_MIN:
        return None
    if g.fresnel_scalar is None:
        fresnel_power, bias = CHROME_FRESNEL
    else:
        fresnel_power, bias = GLOSS_FRESNEL_POWER, round(g.f0, 3)
    if reflection < GLOSS_MIN:
        amount = 0.0
    return GlossMaterial(intensity, power if intensity else 1.0, amount, fresnel_power, bias)


def _distance(a: GlossMaterial, b: GlossMaterial) -> float:
    d = 0.0
    for x, y in ((a.intensity, b.intensity), (a.power, b.power), (a.reflection, b.reflection)):
        d += (math.log(x + 0.01) - math.log(y + 0.01)) ** 2
    return d + (a.bias - b.bias) ** 2 + (a.fresnel_power != b.fresnel_power)


def merge_gloss(counts: dict[GlossMaterial, int], limit: int | None = GLOSS_MAX_MATERIALS) -> dict:
    """{material: the material it is drawn with}: the `limit` most used (by triangles) as
    they are, the others the nearest of those (log distance over the parameters)."""
    if limit is None or len(counts) <= limit:
        return {m: m for m in counts}
    kept = sorted(counts, key=lambda m: (-counts[m], m))[:limit]
    return {m: m if m in kept else min(kept, key=lambda k: (_distance(m, k), k)) for m in counts}


class _GlossMixin:
    def merge_closest_gloss(self) -> None:
        """Release one cockpit MACO. Keep the more used of the closest pair,
        breaking ties by the sorted material order, and compact the UID indices."""
        mats = self.gloss_materials
        a, b = min(itertools.combinations(range(len(mats)), 2), key=lambda p: _distance(mats[p[0]], mats[p[1]]))
        counts = [0] * len(mats)
        for per in self.gloss_report.values():
            for index, triangles in per.items():
                counts[index] += triangles
        keep, drop = (a, b) if counts[a] >= counts[b] else (b, a)
        remap = [i - (i > drop) for i in range(len(mats))]
        remap[drop] = remap[keep]
        del mats[drop]
        self.gloss = {sid: remap[i] for sid, i in self.gloss.items()}
        for technique, per in self.gloss_report.items():
            if drop in per:
                per[keep] = per.get(keep, 0) + per.pop(drop)
            self.gloss_report[technique] = {remap[i]: n for i, n in per.items()}

    def _gloss_texels(self, section, sub, m, image):
        from dsfforza.convert import trim_art
        from dsfforza.formats import carbin

        t_arr = carbin.sub_tri_array(sub)
        if not len(t_arr):
            return None
        sub_drop = self._sub_dropped(id(sub))
        if sub_drop:
            keep = np.ones(len(t_arr), dtype=bool)
            for k in sub_drop:
                if 0 <= k < len(t_arr):
                    keep[k] = False
            t_arr = t_arr[keep]
            if not len(t_arr):
                return None
        h, w = image.shape[:2]
        uv0 = carbin.pool_arrays(section.vertices_for(sub))[2]
        x_off, x_scale, y_off, y_scale = m.uv_transform
        raw = uv0[t_arr]
        pts = np.empty((len(t_arr), 3, 2), dtype=np.float64)
        pts[:, :, 0] = (raw[:, :, 0] * x_scale + x_off) * w
        pts[:, :, 1] = (raw[:, :, 1] * y_scale + y_off) * h
        ys, xs, _ = trim_art.triangles_cells(image.shape, pts)
        texels = image[ys, xs]
        # Trim pictures already contain the shader RGB on an opaque sheet.
        # Keep the existing alpha test for other nodamage materials (badges, cockpit).
        if m.family != fm.WHEEL and not m.technique.startswith("dsf_trim_"):
            from dsfforza.convert import cutout

            opaque = texels[texels[:, 3] >= cutout.ALPHA_PASS]
            texels = opaque if len(opaque) else texels
        return texels

    def _plan_gloss(self, work) -> None:
        """Pick a gloss material (GlossMaterial) for every subsection drawn with the
        Chassis material from nodamage (trims, badges) or the wheel texture (rims) whose
        Forza technique has a specular or a reflection (fm.gloss_params with the car's
        ShaderSettings; a wheel's with its own chain, fm.wheel_shader_settings): Forza's terms
        on the green its texels average as drawn. Full and exterior entries keep at most
        gloss_max distinct ones (merge_gloss). With a classifier (the cockpit), only where
        gloss_filter allows; the green is then taken after lift and tone, as drawn."""
        if not self.gloss_enabled or self.atlases is None:
            return
        if self.classifier is not None and self.gloss_filter is None:
            return

        try:
            settings = fm.shader_settings(self.car_dir)
            wheel_settings = fm.wheel_shader_settings(self.car_dir)  # a wheel's own chain (#424)
        except OSError:
            settings = wheel_settings = {}
        picks: dict[int, tuple[GlossMaterial, str, int]] = {}  # id(sub) -> (material, technique, triangles)
        images: dict[str, np.ndarray] = {}
        for section, section_lods in work:
            for sub in section.subsections:
                if sub.lod not in section_lods or id(sub) in picks or self.material(section, sub) != CHASSIS:
                    continue
                if self.gloss_filter is not None and not self.gloss_filter(section, sub):
                    continue
                m = self.submaterial(section, sub)
                if fm.base_family(m.family) not in (fm.NODAMAGE, fm.WHEEL):
                    continue
                technique = fm.technique_source(m.technique)
                g = fm.gloss_params(wheel_settings if fm.base_family(m.family) == fm.WHEEL else settings, technique)
                if g is None:
                    continue
                floor = GLOSS_GREEN_FLOOR
                if m.kind == "swatch":
                    green, floor = float(self._convert_texel(m.family, *m.colour)[1]), GLOSS_CELL_GREEN_FLOOR
                else:
                    if m.family not in images:
                        w, h, rgba = self.atlases.get(m.family)
                        images[m.family] = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
                    texels = self._gloss_texels(section, sub, m, images[m.family])
                    if texels is None:
                        continue
                    base = fm.base_family(m.family)
                    if self.lift.get(base) or self.tone.get(base):  # the cockpit's lifted trims
                        mean = [int(round(c)) for c in texels.mean(0)]
                        green = float(self._convert_texel(m.family, *mean)[1])
                    else:
                        # Average linear green (what GPCH 155/130 multiplies by g_hReflectionAmount)
                        # and pass its equivalent sRGB 0..255 value to gloss_material.
                        g_lin_mean = float(_srgb_decode_u8_lut()[texels[:, 1]].mean())
                        green = float(_srgb_encode(np.array(g_lin_mean)) * 255.0)
                mat = gloss_material(g, green, floor)
                if mat is not None:
                    picks[id(sub)] = (mat, technique, len(sub.triangles()))
        counts: dict[GlossMaterial, int] = {}
        for mat, _, n in picks.values():
            counts[mat] = counts.get(mat, 0) + n
        merged = merge_gloss(counts, self.gloss_max)
        self.gloss_materials = sorted(set(merged.values()))
        index = {mat: n for n, mat in enumerate(self.gloss_materials)}
        self.gloss, self.gloss_report = {}, {}
        for sid, (mat, technique, n) in picks.items():
            k = index[merged[mat]]
            self.gloss[sid] = k
            per = self.gloss_report.setdefault(technique, {})
            per[k] = per.get(k, 0) + n
