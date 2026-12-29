"""Physical shading for paint, decals, trim, glass and lenses."""

from __future__ import annotations

import numpy as np

from dsfforza.game.car_render.lighting import (
    DAY,
    GROUND_AMBIENT,
    KEY_POWER,
    SKY_AMBIENT,
    SUN_POWER,
    Lighting,
    _environment,
    _sun,
)
from dsfforza.game.car_render.materials import (
    DSF_SPECULAR,
    PAINT_ENV_MULTIPLIER,
    PAINT_FRESNEL_BIAS,
    PAINT_FRESNEL_MIN,
    PAINT_SPEC_MASK,
    PAINT_SPECULAR_POWER,
)
from dsfforza.game.car_render.model import (
    GLASS_HAZE,
    GLASS_TINT,
    PAINT_KINDS,
    SHADING,
    Lens,
    Material,
    Paint,
    _srgb_to_linear,
)
from dsfforza.game.car_render.sampling import _base, _sample
from dsfforza.game.car_render.view import _View


def _channel(t: np.ndarray | None, mask: str | None, n: int) -> np.ndarray:
    if mask is None or t is None:
        return np.ones(n, np.float32)
    ch = t[:, {"r": 0, "g": 1, "b": 2, "a": 3}[mask]]
    # D3D9 sRGB-decodes RGB channels on DSF vehicle textures (dwCaps 0x409008 & 0x8000,
    # Driver.exe 0xbc017e -> 0xbc3b2c), while alpha stays linear.
    return ch if mask == "a" else _srgb_to_linear(ch)


def _decal_rgb(mat, t):
    if mat.pwl:
        from dsfforza.convert.dsf_materials import _pwl_lin_lut

        return _pwl_lin_lut()[np.rint(t[:, :3] * 255).astype(np.uint8)]
    return _srgb_to_linear(t[:, :3])


def _decal_base(mat: Material, t, paint, cos_v):
    alpha = t[:, 3:4]
    tint = np.array(mat.ink_tint, np.float32)
    ink = _decal_rgb(mat, t) * mat.scale * (tint + alpha * (1 - tint))
    p = mat.paint
    if mat.program == "paint" and p is not None and p.stripe is not None:
        ink = np.broadcast_to(np.asarray(p.stripe, np.float32), ink.shape)
    if mat.program == "paint" and mat.alpha_test:
        from dsfforza.convert.paint import diffuse_scales

        # FH1 0xDDABC / FM4 0x3F4F4: clipped stripe_badge carries its own coat,
        # separate from the underlying live body palette (#806).
        f0, scalar = mat.decal_coat
        f = np.clip(scalar * (f0 + (1 - f0) * (1 - np.clip(cos_v, 0, 1)) ** 5), 0, 1)
        trans = (1 - f)[:, None]
        ink = ink * diffuse_scales(ink)[:, None] * trans
        if p is not None and p.power == 5:
            paint = np.broadcast_to(np.asarray(p.c2, np.float32), (len(t), 3))
        paint = paint * trans
    elif mat.program == "paint" and not mat.alpha_test and p is not None and p.power == 5:
        from dsfforza.convert.paint import diffuse_scales

        # Same diffuse budget and transmission as FORZA_Decal.
        # Paint.at already includes both on the pigment beneath the ink.
        f = p.bias + (1 - p.bias) * (1 - np.clip(cos_v, 0, 1)) ** 5
        ink = ink * (diffuse_scales(ink) * (1 - np.clip(0.9 * p.reflection * f, 0, 1)))[:, None]
    return ink * alpha + paint * mat.paint_scale * (1 - alpha) if mat.paint_blend else ink


def _shade_trim(mat, view, light, nn, uv, occlusion, rr, lighting, fibre):
    """Native exterior trim under the same offline light rig as the decals."""
    s = mat.trim
    sample = _sample(mat.texture, uv) if mat.texture is not None else None
    base = np.broadcast_to(np.asarray(s.tint[:3], np.float32), nn.shape)
    direct, bump = base, nn
    if s.mode[0]:
        base = base * _decal_rgb(mat, sample)
        if s.mode[1]:
            base *= sample[:, 3:4]
        direct = base
    if fibre is not None:
        bitangent = np.cross(fibre, nn)
        strand = np.where(sample[:, 3:4] < 0.5, bitangent, fibre)
        weight = np.clip(0.5 - 0.5 * (rr * strand).sum(1, keepdims=True), 0, 1)
        direct = base + (np.asarray(s.thread[:3]) - base) * weight
        xy = _sample(mat.weave, uv)[:, [3, 1]] * 2 - 1
        bump = (
            nn * np.sqrt(np.maximum(0, 1 - (xy * xy).sum(1, keepdims=True))) - fibre * xy[:, :1] + bitangent * xy[:, 1:]
        )
        bump /= np.maximum(np.linalg.norm(bump, axis=1, keepdims=True), 1e-9)
    occ = occlusion[:, None]
    sky = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1 + nn[:, 1:2]) / 2) * occ * lighting.ambient
    exposure = np.clip(occ * 1.6, 0, 1)
    diffuse = np.maximum(bump @ light, 0)[:, None] * KEY_POWER * lighting.key * (1 - s.mode[2])
    reflected = rr - 2 * (rr * bump).sum(1, keepdims=True) * bump
    lobe = (
        np.maximum(reflected @ light, 0) ** s.gloss[3] + SUN_POWER * np.maximum(reflected @ _sun(view), 0) ** s.gloss[3]
    )
    spec = lobe[:, None] * lighting.key * DSF_SPECULAR * np.asarray(s.gloss[:3])
    lit = base * sky + direct * diffuse * exposure + spec * occ
    ve = (rr * nn).sum(1, keepdims=True)
    env = np.clip(_environment(rr - 2 * ve * nn) * lighting.env, 0, 1) * exposure
    f = s.thread[3] + (1 - s.thread[3]) * np.clip(1 + ve, 0, 1) ** 5
    return lit + np.clip(f * s.reflection, 0, 1) * (env - lit), f[:, 0]


def _shade_emboss(mat: Material, view: _View, light, nn, uv, ao, rr, lighting: Lighting, tangent):
    """FORZA_CockpitEmboss_LOD1: tangent-space normal perturbation across all four DSF lighting terms."""
    emb = mat.emboss
    t = _sample(mat.texture, uv) if mat.texture is not None else None
    if t is not None:
        base = _decal_rgb(mat, t) * np.asarray(emb.tint[:3], np.float32)
    else:
        base = np.broadcast_to(np.asarray(emb.tint[:3], np.float32), nn.shape)

    n_unit = nn / np.maximum(np.linalg.norm(nn, axis=1, keepdims=True), 1e-9)
    bump = n_unit
    if mat.normal_map is not None and tangent is not None:
        nrm_s = _sample(mat.normal_map, uv)
        nx = 2.0 * nrm_s[:, 3:4] - 1.0
        ny = 2.0 * nrm_s[:, 1:2] - 1.0
        nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))
        # Match FH4 PSO L132-134 directly: normalize interpolated T without Gram-Schmidt.
        t_in = tangent[:, :3]
        t_len = np.linalg.norm(t_in, axis=1, keepdims=True)
        t_vec = np.where(t_len > 1e-6, t_in / np.maximum(t_len, 1e-9), 0.0)
        handed = np.where(tangent[:, 3:4] >= 0.0, 1.0, -1.0)
        b_raw = np.cross(n_unit, t_vec) * handed
        b_len = np.linalg.norm(b_raw, axis=1, keepdims=True)
        b_vec = np.where(b_len > 1e-6, b_raw / np.maximum(b_len, 1e-9), 0.0)
        scale = float(emb.normal_scale)
        raw_bump = nz * n_unit + (scale * nx) * t_vec + (scale * -ny) * b_vec
        rb_len = np.linalg.norm(raw_bump, axis=1, keepdims=True)
        bump = np.where(rb_len > 1e-6, raw_bump / np.maximum(rb_len, 1e-9), n_unit).astype(np.float32)

    # Match vanilla GPCH 169 (_Interior, PS 92496A8B L346): scale ambient, directional, specular,
    # and environment shadow directly by vertex ao (s0.w / 4096).
    ao_val = np.clip(ao, 0.0, 1.0)[:, None]
    # 1. Hemisphere ambient using N_bump (keeps emboss relief crisp in cabin shadow).
    ambient = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1.0 + bump[:, 1:2]) / 2.0) * ao_val * lighting.ambient
    # 2. Directional diffuse using N_bump.
    direct = np.maximum(bump @ light, 0.0)[:, None] * KEY_POWER * lighting.key * ao_val
    # 3. Specular highlight using reflect(-E, N_bump) (rr = -E).
    refl = rr - 2.0 * np.einsum("ni,ni->n", rr, bump)[:, None] * bump
    spec_amt, spec_pow, f0, f_scalar = emb.gloss
    pw = max(float(spec_pow), 1e-4)
    lobe = np.maximum(refl @ light, 0.0) ** pw + SUN_POWER * np.maximum(refl @ _sun(view), 0.0) ** pw
    spec = lobe[:, None] * lighting.key * (DSF_SPECULAR * spec_amt) * ao_val
    # 4. Environment reflection using N_bump and Fresnel using dot(N_bump, E).
    cos_v = np.clip(-np.einsum("ni,ni->n", bump, rr), 0.0, 1.0)
    f = np.clip(f_scalar * (f0 + (1.0 - f0) * (1.0 - cos_v) ** 5), 0.0, 1.0)
    env = np.clip(_environment(refl) * lighting.env, 0.0, 1.0) * ao_val
    lit = base * (ambient + direct) + spec
    out = lit + f[:, None] * (env - lit)
    return out.astype(np.float32), f.astype(np.float32)


def _shade_physical(mat: Material, view: _View, light, nn, uv, occlusion, rr, lighting: Lighting):
    """A material with its own Shading (dsf_shading, forza_render): light x base plus
    Phong specular and a Fresnel reflection, each masked by a texel channel."""
    sh = mat.shading
    cos_v = np.clip(-np.einsum("ni,ni->n", nn, rr), 0, 1)
    t = _sample(mat.texture, uv) if mat.texture is not None else None
    colour = mat.paint.at(cos_v) if mat.kind in PAINT_KINDS and mat.paint is not None else mat.colour
    base = _base(mat, t, colour, len(nn)) * mat.scale
    if mat.decal and t is not None:
        base = _decal_base(mat, t, mat.paint.at(cos_v) if mat.paint is not None else mat.colour, cos_v)
    elif mat.paint_blend and t is not None:
        paint = mat.paint.at(cos_v) if mat.paint is not None else mat.colour
        a = t[:, 3:4]
        base = base * a + paint * (1 - a)
    refl = rr - 2 * np.einsum("ni,ni->n", rr, nn)[:, None] * nn
    if sh.paint:
        mask = _channel(t, sh.mask, len(nn)) if mat.packed else np.full(len(nn), PAINT_SPEC_MASK, np.float32)
        p = mat.paint or Paint(tuple(mat.colour), tuple(mat.colour))
        return _shade_paint(p, view, light, nn, base, mask, occlusion, refl, cos_v, lighting)
    f = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** sh.fresnel_power
    blur = refl * sh.gloss + nn * (1 - sh.gloss)
    blur /= np.maximum(np.linalg.norm(blur, axis=1, keepdims=True), 1e-9)
    env = _environment(blur) * lighting.env
    occ = occlusion[:, None]
    ambient = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1 + nn[:, 1:2]) / 2) * occ * lighting.ambient
    lambert = np.clip(nn @ light, 0, None)[:, None] * KEY_POWER * lighting.key
    if sh.phong:
        lobe = np.clip(refl @ light, 0, None)
    else:
        half = light[None] - rr
        half /= np.linalg.norm(half, axis=1, keepdims=True)
        lobe = np.clip(np.einsum("ni,ni->n", nn, half), 0, None)
    spec = sh.highlight * lobe**sh.power * lighting.key
    if sh.phong:  # compare renders: the sun ahead of the camera too (glints on flat panels, #176)
        spec = spec + sh.highlight * np.clip(refl @ _sun(view), 0, None) ** sh.power * SUN_POWER * lighting.key
    spec = spec * _channel(t, sh.spec_mask, len(nn))
    r = f * sh.reflect * _channel(t, sh.mask, len(nn))
    out = (
        base * (ambient + lambert * np.clip(occ * 1.6, 0, 1)) * sh.diffuse
        + env * r[:, None] * np.clip(occ * 1.6, 0, 1)
        + spec[:, None] * occ
    )
    if mat.decal and t is not None:
        reflected = np.clip(env, 0, 1) * np.clip(occ * 1.6, 0, 1)
        lit = base * (ambient + lambert * np.clip(occ * 1.6, 0, 1)) + spec[:, None] * occ
        lit += reflected * _decal_rgb(mat, t) * mat.cube_tint
        if mat.program == "paint" and mat.alpha_test:
            out = lit + np.clip(r[:, None], 0, 1) * reflected
        else:
            out = lit + np.clip(r[:, None], 0, 1) * (reflected - lit)
    return out, f


def _shade_paint(p: Paint, view: _View, light, nn, a, mask, occlusion, refl, cos_v, lighting: Lighting):
    """DSF's paint program (research/paint-re.md, "The pixel shader") in this renderer's
    light, for the albedo a (N, 3) and the texel's green `mask` (N,):

        light x A + DSF_SPECULAR x mask x ((R.L)^1500 + sheen x (R.L)^sheen_power x A)
          + env x sat(mask x max(0.025, (1 - N.E)^reflection_power - 0.5) x reflection x 3)

    The sheen takes the paint's colour; the reflection is almost off on panels facing the
    camera and grows past N.E 0.5. Returns (colour, the reflection's Fresnel term)."""
    occ = occlusion[:, None]
    ambient = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1 + nn[:, 1:2]) / 2) * occ * lighting.ambient
    lambert = np.clip(nn @ light, 0, None)[:, None] * KEY_POWER * lighting.key
    spec = np.zeros_like(a)
    for towards, power in ((light, 1.0), (_sun(view), SUN_POWER)):
        lobe = np.clip(refl @ towards, 1e-4, None)[:, None]
        spec = spec + (lobe**PAINT_SPECULAR_POWER + p.sheen * lobe**p.sheen_power * a) * power
    spec = spec * (DSF_SPECULAR * lighting.key) * mask[:, None]
    f = np.maximum(PAINT_FRESNEL_MIN, (1 - cos_v) ** p.reflection_power + PAINT_FRESNEL_BIAS)
    r = (mask * f * p.reflection * PAINT_ENV_MULTIPLIER)[:, None]
    lit = np.clip(occ * 1.6, 0, 1)
    out = a * (ambient + lambert * lit) + np.clip(_environment(refl) * lighting.env * r, 0, 1) * lit + spec * occ
    return out, f


def _shade_glass(mat: Material, light, n, uv, ray, lighting: Lighting = DAY) -> tuple[np.ndarray, np.ndarray]:
    """(reflected light added on top, fraction of the light behind let through). In the game's
    light (lighting.exposure set) DSF glass is drawn as the game draws GLOBAL_Glass: opaque by
    its texel's blue read as sRGB (the windows' 191: 52%), raised by the glint, with no tint,
    so a lamp under a window keeps about half its glow (research/lights-re.md, "Glass and
    lenses over a lamp": 0.50 measured). Otherwise, and for Forza's glass, the garage
    pictures' clear glass."""
    sh = SHADING["glass"]
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0, 1)
    f = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** 5
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    half = light[None] - ray
    half /= np.linalg.norm(half, axis=1, keepdims=True)
    spec_scale = lighting.key if lighting.spec is None else lighting.spec
    spec = sh.highlight * np.clip(np.einsum("ni,ni->n", n, half), 0, None) ** sh.power * spec_scale
    add = (
        _environment(refl) * lighting.env * f[:, None] * sh.reflect
        + spec[:, None]
        + GLASS_HAZE * (lighting.ambient * lighting.haze)
    )
    through = (1 - f)[:, None] * GLASS_TINT
    if lighting.exposure is not None and mat.texture is not None:
        opacity = np.maximum(_srgb_to_linear(_sample(mat.texture, uv)[:, 2]), np.clip(spec, 0, 1))
        through = np.repeat((1 - opacity)[:, None], 3, axis=1)
    return add, through


def _shade_lens(mat: Material, light, n, uv, ray, occlusion, lighting: Lighting, lamp, lamp_rgb):
    """See-through lamp glass (Material.lens): (light added on top, light behind let
    through (N, 3)). The texel's opaque share is lit like a surface and tints what is
    behind; an emissive lens glows by its texel alpha."""
    lens = mat.lens or Lens()
    sh = mat.shading or SHADING["glass"]
    if lens.technique and mat.texture is not None:
        from dsfforza.convert import lenses

        f = lenses.lens_filter(lens.technique, _sample(mat.texture, uv)[:, :3] * 255, lens.settings or {})
        cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0, 1)
        fres = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** sh.fresnel_power
        refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
        add = _environment(refl) * lighting.env * (fres * sh.reflect)[:, None]
        return add, np.clip(f * (1 - fres)[:, None], 0, 1).astype(np.float32)
    if mat.texture is not None:
        t = _sample(mat.texture, uv)
        o = np.clip(np.maximum(t[:, 3] * lens.alpha, lens.floor), 0, lens.cap)[:, None]
    else:  # untextured glass: the opacity floor (GlassColor.w), its colour the material's
        t = np.concatenate([np.broadcast_to(mat.colour, (len(n), 3)), np.zeros((len(n), 1))], axis=1)
        t = t.astype(np.float32)
        o = np.full((len(n), 1), min(lens.floor, lens.cap), np.float32)
    texel = _srgb_to_linear(t[:, :3])
    lin = texel * mat.scale
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0, 1)
    f = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** sh.fresnel_power
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    lobe = np.clip(refl @ light, 0, None)
    spec = sh.highlight * lobe**sh.power * lighting.key
    occ = occlusion[:, None]
    ambient = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1 + n[:, 1:2]) / 2) * occ * lighting.ambient
    lambert = np.clip(n @ light, 0, None)[:, None] * KEY_POWER * lighting.key
    add = o * lin * (ambient + lambert) * sh.diffuse + _environment(refl) * lighting.env * (f * sh.reflect)[:, None]
    add += spec[:, None]
    if mat.emissive and lamp_rgb is not None and lamp is not None:
        on = lamp >= 0
        add[on] += t[on, 3:4] * lamp_rgb[lamp[on]]
    # Forza blends glass at its opacity in its square light space (SRCALPHA, INVSRCALPHA on sqrt
    # output; research/forza-lenses-re.md section 7): (1 - opacity)^2 of what is behind passes.
    through = (1 - o) ** 2 * (1 - f)[:, None]
    return add, np.clip(np.broadcast_to(through, (len(n), 3)), 0, 1).astype(np.float32)
