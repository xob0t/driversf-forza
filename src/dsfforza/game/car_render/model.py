"""Scene geometry, cameras, materials, paint and linear colour conversion."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

PAINT_UIDS = {bytes.fromhex("001283358afd1027"), bytes.fromhex("10122b9653b14e2a")}
GLASS_UIDS = {bytes.fromhex("001283369afd1027"), bytes.fromhex("10122b9953b14e2a")}
INTERIOR_GLASS_UIDS = {bytes.fromhex("0012cc8576953429")}  # GLOBAL_Glass_LOD5: interior windows
TRIM_UIDS = {bytes.fromhex("0012833b12fe1027"), bytes.fromhex("10122b9753b14e2a")}
CHROME_UIDS = {bytes.fromhex("a012f01306d57a2a"), bytes.fromhex("00128338d7fd1027")}


@dataclass(frozen=True)
class Camera:
    """yaw: degrees from straight ahead towards the car's right side; pitch:
    degrees above the horizon; distance: eye to the car's centre in car lengths
    (smaller = stronger perspective)."""

    yaw: float
    pitch: float
    distance: float
    # A camera at a point instead (the cockpit view): car-space eye, view direction and
    # horizontal field of view in degrees; yaw, pitch and distance are then unused.
    eye: tuple[float, float, float] | None = None
    look: tuple[float, float, float] | None = None
    fov: float = 70.0


VANILLA_CAMERA = Camera(yaw=36.5, pitch=13.0, distance=1.3)  # median of 24 vanilla pictures (gui-assets.md, "Camera")


@dataclass
class Shading:
    """How a material class is lit (linear colour space)."""

    diffuse: float  # scale of the base colour under the lights
    f0: float  # Fresnel reflectance at normal incidence
    reflect: float  # environment reflection strength (times Fresnel)
    gloss: float  # 0 = the environment blurred to the normal, 1 = a mirror
    highlight: float  # key-light specular strength
    power: float  # key-light specular exponent
    # Compare renders (dsf_shading, harness/forza_render.py): Phong's (R.L)^power, as
    # DSF's and Forza's programs have it, instead of Blinn's (N.H)^power; the specular and
    # reflection times a texel channel ("g" green, "a" alpha; DSF's programs mask them so);
    # Schlick's Fresnel power.
    phong: bool = False
    mask: str | None = None  # the reflection's
    fresnel_power: float = 5.0
    spec_mask: str | None = None  # the specular's
    paint: bool = False  # DSF's paint program instead (_shade_paint), its terms from Material.paint


# Studio material responses and base light rig (authored domain: "Garage-picture look"
# in AGENTS.md). Garage pictures scale and tone this rig via GARAGE_STUDIO, validated
# across five prefix-grouped folds on all 142 vanilla cards and the 103-card strict
# split (research/gui-assets.md, "Studio search"). The unscaled DAY preset (exposure None,
# EXPOSURE = 0.85) is kept for render_compare / forza_render / decal_audit / lamp_audit.
SHADING = {
    "paint": Shading(1.0, 0.05, 0.15, 1.0, 0.45, 150.0),
    "metallic": Shading(1.0, 0.08, 0.15, 1.0, 0.6, 80.0),
    "trim": Shading(1.0, 0.03, 0.1, 0.4, 0.15, 20.0),
    "tyre": Shading(1.0, 0.02, 0.03, 0.1, 0.05, 8.0),
    "chrome": Shading(0.15, 0.75, 1.0, 1.0, 2.0, 200.0),
    "lights": Shading(1.0, 0.06, 0.3, 1.0, 2.0, 200.0),
    "wheel": Shading(0.9, 0.2, 0.24, 0.7, 0.8, 60.0),
    "textured": Shading(1.0, 0.04, 0.18, 0.8, 0.5, 60.0),
    "interior": Shading(0.85, 0.02, 0.045, 0.3, 0.1, 10.0),
    "glass": Shading(0.0, 0.06, 0.3, 1.0, 2.5, 300.0),
}
GLASS_TINT = np.array([0.55, 0.6, 0.64])  # transmitted light through one glass layer (linear)
GLASS_HAZE = np.array([0.012, 0.014, 0.018])  # glass's own colour seen on top


@dataclass
class Material:
    kind: str  # a SHADING key
    texture: np.ndarray | None  # (h, w, 4) float32 0..1, sRGB as stored
    colour: np.ndarray  # linear RGB, the base without a texture (paint: the paint's colour 2)
    packed: bool = False  # a shared SSIC texture: channel-packed, red is the grey level
    paint: Paint | None = None  # paint kinds: the palette entry (colour by the view angle)
    # Compare renders only (the garage picture leaves these as they are):
    shading: Shading | None = None  # instead of SHADING[kind]
    scale: float = 1.0  # the texel colour times this (linear light)
    paint_blend: bool = False  # texel x alpha + paint x (1 - alpha): Forza's paint shaders
    pwl: bool = False  # Forza source atlas, before PWL-to-sRGB conversion
    decal: bool = False
    paint_scale: float = 1.0
    ink_tint: tuple[float, float, float] = (1.0, 1.0, 1.0)
    cube_tint: float = 0.0
    decal_coat: tuple[float, float] = (0.0, 0.0)  # (f0, FresnelScalar) for clipped stripe_badge
    alpha_test: bool = False  # texels with alpha under one half are holes
    emissive: bool = False  # glows by texel alpha x the triangle's lamp colour (lit modes)
    lens: Lens | None = None  # kind "lens": see-through lamp glass, opacity from the texel
    optics: Optics | None = None  # kind "optics_*": native Forza GPU lamp optics shader
    forza_lamp: object | None = None  # ForzaLampSpec: decoded Forza race lamp/lens/cover/reflector shader
    emit_texture: np.ndarray | None = None  # kind "optics_cover": linear g_texCoverEmitMap (R=sqrt(M/Mmax), A=M_dsf)
    program: str = ""  # what draws it, for the reports: a DSF material class or a Forza role
    name: str = ""  # the DSF material's name or the Forza technique
    uid: bytes = b""  # the DSF material's UID
    trim: object | None = None  # trims.Surface, from the MACO or source settings
    weave: np.ndarray | None = None
    emboss: Emboss | None = None  # FORZA_CockpitEmboss_LOD1 normal-mapped emboss
    normal_map: np.ndarray | None = None  # linear DXT5_NM (A = nx, G = ny)
    cull_backfaces: bool = False  # verified opaque DSF colour passes in physical renders
    glass_texkill: bool = False  # GLOBAL_Glass* pixel shader texkill (linear tex.b < 0.01)


@dataclass(frozen=True)
class Emboss:
    """Parameters for FORZA_CockpitEmboss_LOD1 (kind 1 tangent-space normal map)."""

    clip: float = -1.0
    normal_scale: float = 1.0
    gloss: tuple[float, float, float, float] = (0.03, 24.0, 0.04, 0.0)
    tint: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 0.0)


@dataclass(frozen=True)
class Optics:
    """Native Forza GPU lamp optics parameters decoded from FORZA_* MACO MARPs."""

    mode: str  # "mul" | "refl" | "cover" | "backing" | "lamp_glass"
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    bias: tuple[float, float, float] = (0.0, 0.0, 0.0)
    direct: float = 0.1
    glancing: float = 0.4
    fresnel_scale: float = 1.0
    fresnel_power: float = 5.0
    fresnel_bias_a: float = 0.0
    glass_color: tuple[float, float, float, float] = (0.01, 0.01, 0.01, 0.3)
    paint_scale: float = 1.0
    max_opacity: float = 1.0
    f0: float = 0.3141
    fresnel_scalar: float = 0.6
    is_textured: bool = False
    spec_power: float = 50.0
    spec_intensity: float = 0.0
    spec_color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    env_dampner: float = 1.0  # DynamicEnvLightmapDampner
    emit_max: float = 0.0  # v3: M_max; v4: enabled flag (1.0 when g_texCoverEmitMap active)
    emit_mid_z: float = 0.0  # legacy v3 rear-half Z cutoff
    emit_uv: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    # v4 FORZA_LampCover uniform 4-channel cross-term parameters:
    cover_v4: bool = False
    cover_slot_l: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    cover_slot_r: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    cover_inv_scale: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    cover_col0: tuple[float, float, float] = (0.0, 0.0, 0.0)
    cover_col0_run: tuple[float, float, float] = (0.0, 0.0, 0.0)
    cover_run_lvl0: float = 0.0
    cover_col1: tuple[float, float, float] = (0.0, 0.0, 0.0)
    cover_col2: tuple[float, float, float] = (0.0, 0.0, 0.0)
    cover_col3: tuple[float, float, float] = (0.0, 0.0, 0.0)
    # v4 FORZA_LampBacking & FORZA_LampGlass parameters:
    ambient_color: tuple[float, float, float] = (0.1, 0.1, 0.1)
    cube_scale: float = 0.9
    is_lamp_glass: bool = False
    is_fm4: bool = False
    mask_mode: int = 0  # 0=FH1 tex.a, 1=FM4 tex.rgb, 2=uniform 1.0
    inv_slot_scale: float = 0.0
    glow_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    glow_run_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    run_lvl: float = 0.0
    fh4_pbr: tuple[bool, float] | None = None  # IsMetal, gloss


@dataclass(frozen=True)
class Lens:
    """See-through lamp glass (kind "lens"): opacity min(max(texel alpha x alpha,
    floor), cap); (1 - opacity)^2 of what is behind passes (Forza's blend).
    A Forza detail_glass_* lens (technique set) is a filter instead: what is behind times
    lenses.lens_filter of its texel and the car's glass settings (lenses.glass_settings),
    with no colour or glow of its own (research/forza-lenses-re.md)."""

    floor: float = 0.0
    cap: float = 1.0
    alpha: float = 1.0
    tint: float = 1.0
    technique: str = ""
    settings: dict | None = None


PAINT_KINDS = ("paint", "metallic")
OPTICS_KINDS = ("optics_mul", "optics_refl", "optics_cover", "optics_glass")
OPAQUE_OPTICS_KINDS = ("optics_backing",)
TRANSPARENT_KINDS = ("glass", "lens", "trim_alpha", *OPTICS_KINDS)
_OPTICS_RANK = {
    "trim_alpha": 0,
    "optics_mul": 1,
    "optics_refl": 2,
    "optics_glass": 3,
    "optics_cover": 3,
    "lens": 3,
    "glass": 4,
}


@dataclass
class LampInfo:
    """One lamp a scene's triangles light with: DSF's light-table type (flags b3) and
    colour (b2) bytes, or a Forza lamp function (harness/forza_render.py)."""

    type: int = 0
    colour: int = 8
    function: str = ""
    reference_tint: tuple[float, float, float] | None = None


@dataclass
class Scene:
    """Triangles (T): positions (T, 3, 3), normals (T, 3, 3), UV0 (T, 3, 2),
    sky / AO term (T, 3), material index (T,); inside (T,): from the interior entry.
    Compare renders add lamp (T,): index into lamps, -1 for none; tag (T,): an index
    the caller keeps its own per-triangle data under (the Forza origin, render_compare)."""

    pos: np.ndarray
    nrm: np.ndarray
    uv: np.ndarray
    ao: np.ndarray
    mat: np.ndarray
    materials: list[Material]
    inside: np.ndarray | None = None
    lamp: np.ndarray | None = None
    lamps: list[LampInfo] | None = None
    tag: np.ndarray | None = None
    info: dict | None = None  # what load_scene read: hubs, entry kinds, paint
    trans_order: np.ndarray | None = None  # (T,) int32: MODL extra=0x7 draw order (0..T-1), -1 none

    fibre: np.ndarray | None = None  # (T,3,3), oT5 at each carbon corner
    tangent: np.ndarray | None = None  # (T,3,4), DSF-space tangent (T.xyz, handedness) from s12

    def bounds(self) -> tuple[np.ndarray, np.ndarray]:
        """Cached (lo, hi) corners of self.pos, invalidated if self.pos is rebound."""
        cached = self.__dict__.get("_bounds_cache")
        if cached is not None and cached[0] is self.pos:
            return cached[1]
        pts = self.pos.reshape(-1, 3)
        res = (pts.min(axis=0), pts.max(axis=0))
        self.__dict__["_bounds_cache"] = (self.pos, res)
        return res

    def _pos_f32(self) -> np.ndarray:
        """Cached C-contiguous float32 array of self.pos, invalidated if self.pos is rebound."""
        cached = self.__dict__.get("_pos_f32_cache")
        if cached is not None and cached[0] is self.pos:
            return cached[1]
        arr = np.ascontiguousarray(self.pos, dtype=np.float32)
        self.__dict__["_pos_f32_cache"] = (self.pos, arr)
        return arr

    @property
    def glass(self) -> np.ndarray:
        kinds = np.array([m.kind == "glass" for m in self.materials])
        return kinds[self.mat]

    @property
    def transparent(self) -> np.ndarray:
        kinds = np.array([m.kind in TRANSPARENT_KINDS for m in self.materials])
        return kinds[self.mat]

    def subset(self, keep: np.ndarray) -> Scene:
        """The triangles where keep (T,) is true (materials and lamps shared)."""

        def cut(a):
            return None if a is None else a[keep]

        return Scene(
            self.pos[keep],
            self.nrm[keep],
            self.uv[keep],
            self.ao[keep],
            self.mat[keep],
            self.materials,
            cut(self.inside),
            cut(self.lamp),
            self.lamps,
            cut(self.tag),
            self.info,
            cut(self.trans_order),
            cut(self.fibre),
            cut(self.tangent),
        )

    @staticmethod
    def join(scenes: list[Scene]) -> Scene:
        """One scene of several (their materials and lamps appended; tags kept)."""
        materials, lamps, parts = [], [], []
        for s in scenes:
            m0, l0 = len(materials), len(lamps)
            materials += s.materials
            lamps += s.lamps or []
            n = len(s.mat)
            lamp = s.lamp if s.lamp is not None else np.full(n, -1, np.int32)
            parts.append(
                (
                    s.pos,
                    s.nrm,
                    s.uv,
                    s.ao,
                    s.mat + m0,
                    s.inside if s.inside is not None else np.zeros(n, bool),
                    np.where(lamp >= 0, lamp + l0, -1).astype(np.int32),
                    s.tag if s.tag is not None else np.full(n, -1, np.int64),
                    s.trans_order if s.trans_order is not None else np.full(n, -1, np.int32),
                )
            )
        cols = list(zip(*parts))
        has_order = any(s.trans_order is not None for s in scenes)
        return Scene(
            *(np.concatenate(c) for c in cols[:5]),
            materials,
            np.concatenate(cols[5]),
            np.concatenate(cols[6]),
            lamps,
            np.concatenate(cols[7]),
            scenes[0].info if scenes else None,
            np.concatenate(cols[8]) if has_order else None,
            np.concatenate([s.fibre if s.fibre is not None else np.zeros_like(s.pos) for s in scenes])
            if any(s.fibre is not None for s in scenes)
            else None,
            np.concatenate(
                [s.tangent if s.tangent is not None else np.zeros((*s.pos.shape[:2], 4), np.float32) for s in scenes]
            )
            if any(s.tangent is not None for s in scenes)
            else None,
        )


@dataclass(frozen=True)
class Paint:
    """A palette entry as the paint shader uses it (research/paint-re.md, "The pixel
    shader"): colour 2 mixed toward colour 3 by bias + (1 - bias) (1 - n.v)^power,
    linear RGB, the albedo itself. Most vanilla entries are a dark colour 2 with a
    lighter colour 3 at grazing angles only (power 5 to 15); a flat colour has
    colour 2 = colour 3. The rest is the clear coat: the reflection
    (g_hCustomReflectionAmount, g_hCustomFresnelPower) and the second specular, tinted by
    the paint (g_hSecondSpecularIntensity, g_hSecondSpecularPower)."""

    c2: tuple[float, float, float]
    c3: tuple[float, float, float]
    power: float = 1.0
    bias: float = 0.0
    metallic: bool = False
    reflection: float = 0.5
    reflection_power: float = 1.0
    sheen: float = 0.1
    sheen_power: float = 5.0
    stripe: tuple[float, float, float] | None = None
    base_index: int = 0

    @staticmethod
    def sheet(params: dict) -> int:
        """Match sampleBase's disjoint half-unit windows (Driver.exe 0x8993A6..40F)."""
        from dsfforza.convert.decal_shaders import BASE_TEXTURES

        c2, c3 = params["g_vec3TintColour2"], params["g_vec3TintColour3"]
        if len(c2) < 4 or len(c3) < 4:
            return 0
        selector = c3[3] - c2[3]
        return next((i for i in range(1, len(BASE_TEXTURES)) if abs(selector - i) < 0.5), 0)

    @classmethod
    def flat(cls, srgb: tuple[int, int, int], metallic: bool = False) -> Paint:
        lin = tuple(float(_srgb_to_linear(c / 255)) for c in srgb)
        return cls(lin, lin, 1.0, 0.0, metallic)

    @classmethod
    def entry(cls, params: dict) -> Paint:
        """A palette entry (paint.spsp_params) as stored; the shared material's clear coat
        where the entry has none (the two vehicles with 7 parameters)."""
        from dsfforza.convert import paint

        d = cls((0.0,) * 3, (0.0,) * 3)
        return cls(
            tuple(float(x) for x in params["g_vec3TintColour2"][:3]),
            tuple(float(x) for x in params["g_vec3TintColour3"][:3]),
            float(params.get("g_fresnelpower", d.power)),
            float(params.get("g_fresnelbias", d.bias)),
            "g_vec4TintColour1_Alpha" in params and paint.is_metallic(params),
            float(params.get("g_hCustomReflectionAmount", d.reflection)),
            float(params.get("g_hCustomFresnelPower", d.reflection_power)),
            float(params.get("g_hSecondSpecularIntensity", d.sheen)),
            float(params.get("g_hSecondSpecularPower", d.sheen_power)),
            paint.stripe_colour(params),
            base_index=cls.sheet(params),
        )

    def at(self, ndv: np.ndarray) -> np.ndarray:
        """(N, 3) linear paint colour at the cosines ndv between normal and view."""
        f = self.bias + (1 - self.bias) * (1 - np.clip(ndv, 0, 1)) ** self.power
        c2, c3 = np.array(self.c2, np.float32), np.array(self.c3, np.float32)
        return c2[None] + f[:, None] * (c3 - c2)[None]


# Default paint parameters from SSIC GLOBAL_Chassis (001283358afd1027) and
# GLOBAL_Chassis_LOD1 (10122b9653b14e2a) MACO MARPs when an archive has no SPSS
# palette: g_vec3TintColour2 = (0.8, 0, 0), g_vec3TintColour3 = (0, 0, 0),
# g_hSecondSpecularIntensity = 1.0, g_hSecondSpecularPower = 3.0 (confirmed-static).
DEFAULT_PAINT = Paint((0.8, 0.0, 0.0), (0.0, 0.0, 0.0), sheen=1.0, sheen_power=3.0)


def _srgb_to_linear(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)
