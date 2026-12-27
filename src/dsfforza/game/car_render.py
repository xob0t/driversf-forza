"""Software render of a converted car for its garage picture (research/gui-assets.md).

The garage picture of a car without an FH1 thumbnail is drawn from the ported
archive: the clean exterior entry (kind 2, which holds its own cabin) and the
wheel part once per UPVH hub (`interior=False`; `load_scene` also supports
compositing kind 1 for `render_compare`). NumPy raster and shading, Pillow for
the garage blur.

- every triangle is cut into pixel tiles and tested against the pixel centres
  (`_fragments`); per pixel the nearest fragment wins (z-buffer, 1 / z);
- opaque surfaces first, then up to two glass layers in front of them, each
  shaded from its triangle's perspective-correct barycentrics (deferred);
- materials by DSF material UID (the shared paint, glass, trim, tyre and
  chrome materials) and by the local material's name (Lights, Interior,
  Chassis), with their own textures (local DRSPs and the archive's shared
  SSIC chunk);
- light: a soft studio environment (bright sky, dark floor) seen in
  reflections with Schlick's Fresnel term, a key light from the camera's
  upper left, the vertex sky / AO term (vehicle-model.md) as ambient
  occlusion, and the garage cards' soft silhouette shadow.

The camera matches the vanilla garage pictures (`VANILLA_CAMERA`; measured with
`dsff gui_assets camera`, research/gui-assets.md "Camera").

The same renderer draws the comparison renders of `dsff render_compare`
(research/render-compare.md): `load_scene(..., physical=True)` shades each
material with its DSF program's terms and its own parameters (`dsf_shading`),
gives every triangle its lamp (vertex semantic 9 byte 2 and the UPVH light table)
and loads any entry (the clean exterior, the full entry at one LOD mask, the
interior); `rasterize` keeps which triangle each pixel shows (the ID buffer) and
`shade` lights the same frame by day, with the lamps lit by day, or in the dark
mood (`Lighting`).
"""

from __future__ import annotations

import functools
import math
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.convert.dsf_common import TYRE_UIDS, WHEEL_BLUR_UIDS
from dsfforza.formats.vehicle_mesh import child, payload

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

# Studio environment, linear RGB (scaled by GARAGE_STUDIO for garage pictures, and by
# DAY / DAY_LIT / DARK for render_compare / forza_render).
ENV_ZENITH = np.array([0.25, 0.25, 0.25])
ENV_HORIZON = np.array([0.04, 0.0425, 0.0475])
ENV_GROUND = np.array([0.015, 0.015, 0.016])
ENV_FLOOR_FAR = np.array([0.06, 0.06, 0.065])
SOFTBOX_DIR = np.array([0.45, 0.75, -0.5]) / np.linalg.norm([0.45, 0.75, -0.5])
SOFTBOX_EDGE = (0.86, 0.95)  # cosines: dark outside the first, full inside the second
SOFTBOX = 0.45
KEY_LIGHT = (-0.5, 0.55, 0.55)  # towards the light, car frame before the camera turn (see _light)
KEY_POWER = 0.96
SKY_AMBIENT, GROUND_AMBIENT = 0.62, 0.007
EXPOSURE = 0.85
# GPCH 14/26 g_vDirectionalOcclusionAmount.x from SSIC GLOBAL_Chassis(_LOD1) MACOs
# (research/paint-re.md, confirmed-static & confirmed-runtime): dir = 1 + 0.66 * (ao - 1).
DIRECTIONAL_OCCLUSION = 0.66
# TODO(fit, #550): the old world-space floor remains available through shade() and
# serves as the frozen survey control. It lost to the held-out profile (.35018 vs .03813).
COMPARE_SHADOW_ALPHA = 0.75

# Garage only. Horizontal and vertical offsets, Gaussian radius, peak alpha
# byte and reference height in card pixels. Five grouped folds, 142 cards,
# alpha MAE .04396 vs .35129 before (research/gui-assets.md, "Garage drop shadow").
GARAGE_SHADOW = (-6, 9, 2, 92, 232)


# --- the scene -----------------------------------------------------------------------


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
    cull_backfaces: bool = False  # verified opaque DSF colour passes in physical renders
    glass_texkill: bool = False  # GLOBAL_Glass* pixel shader texkill (linear tex.b < 0.01)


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
        )


_SHARED: dict = {}
SHARED_KEEP = 2  # archives whose shared materials stay read (render_compare diff reads two)
_CACHE_LOCK = threading.Lock()


def _decode_texture(stream, texc) -> np.ndarray:
    from dsfforza.formats.dds import decode_dds

    w, h, px = decode_dds(payload(stream, child(texc, "DXTC")))
    # Keep as uint8 (4x smaller than eager float32) without copying `px`; `_sample` / `_sample_clamp`
    # expand only the sampled texels to float32 / 255 on demand.
    return np.frombuffer(px, np.uint8).reshape(h, w, 4)


_SHALLOW_INDEX: dict[tuple[str, int, int], tuple[list, dict[int, int]]] = {}


def _parse_drsp_shallow(stream, mdxn, *, need_mesh: bool = True):
    """Parse MDXN -> DRSP(s) -> direct children, leaving MACO's MARC/MARP trees unparsed
    until a material UID is actually used by a rendered submodel."""
    from dsfforza.formats.chnk import parse_entry

    if mdxn.children is None:
        mdxn = parse_entry(stream, mdxn, depth=1)
    mesh_tags = ("VXCK", "IXCK", "SBMC") if need_mesh else ()
    for drsp in mdxn.children:
        if drsp.tag != "DRSP":
            continue
        if drsp.children is None:
            drsp.children = parse_entry(stream, drsp, depth=0).children
        new_kids = []
        for c in drsp.children:
            if c.children is None and c.tag in ("TEXC", "MACO", *mesh_tags):
                c = parse_entry(stream, c, depth=0)
            new_kids.append(c)
        drsp.children = new_kids
    return mdxn


def _parse_vehc_shallow(stream, orig, *, need_mesh: bool = True):
    """Parse a VEHC's NONR fully and its MDXN/DRSP shallowly (no MACO MARC/MARP recursion)."""
    from dsfforza.formats.chnk import parse_entry

    vehc = parse_entry(stream, orig, depth=0)
    new_kids = []
    for c in vehc.children:
        if c.tag == "NONR":
            new_kids.append(parse_entry(stream, c))
        elif c.tag == "MDXN":
            new_kids.append(_parse_drsp_shallow(stream, c, need_mesh=need_mesh))
        else:
            new_kids.append(c)
    vehc.children = new_kids
    return vehc


def _shallow_archive(archive: Path, stream) -> tuple[list, dict[int, int]]:
    """Parse only the root entry table (depth=0) and SSIC (with MACO MARC/MARP trees left
    unparsed) once per archive file version, returning (root_entries, {spool_id: root_index})."""
    from dsfforza.formats.chnk import parse_entry, read_chunk
    from dsfforza.formats.vehicles import parse_sslp

    st = archive.stat()
    key = (str(archive.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        hit = _SHALLOW_INDEX.get(key)
        if hit is not None:
            return hit
        while len(_SHALLOW_INDEX) >= SHARED_KEEP:
            del _SHALLOW_INDEX[next(iter(_SHALLOW_INDEX))]
        root_entries = read_chunk(stream, 0, depth=0).entries
        ssic_idx = next(i for i, e in enumerate(root_entries) if e.tag == "SSIC")
        ssic = parse_entry(stream, root_entries[ssic_idx], depth=0)
        ssic.children = [
            parse_entry(stream, c)
            if c.tag == "NONR"
            else (_parse_drsp_shallow(stream, c, need_mesh=False) if c.tag == "MDXN" else c)
            for c in ssic.children
        ]
        root_entries[ssic_idx] = ssic
        sslp = parse_sslp(payload(stream, child(child(ssic, "NONR"), "SSLP")))
        by_id = {sid: idx for sid, idx, _ in sslp}
        hit = (root_entries, by_id)
        _SHALLOW_INDEX[key] = hit
        return hit


def _shared(archive: Path, stream, entries) -> tuple[dict, dict, dict, dict]:
    """The archive's shared SSIC materials and textures (uid -> MACO entry / parsed info /
    TEXC entry / decoded texture), indexed once per archive file version without parsing
    unused MACO MARC/MARP trees."""
    from dsfforza.formats.chnk import walk

    st = archive.stat()
    key = (str(archive.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        if key not in _SHARED:
            while len(_SHARED) >= SHARED_KEEP:
                del _SHARED[next(iter(_SHARED))]
            maco_entries, textures = {}, {}
            ssic = next(e for e in entries if e.tag == "SSIC")
            for _, e in walk(ssic.children):
                if e.tag == "TEXC":
                    textures[payload(stream, child(e, "UIDC"))[:8]] = e
                elif e.tag == "MACO":
                    maco_entries[payload(stream, child(e, "MAHE"))[:8]] = e
            _SHARED[key] = (maco_entries, {}, textures, {})
        return _SHARED[key]


def _decode_normals(packed: np.ndarray) -> np.ndarray:
    polar = (packed[:, 0] - 128) / 127 * math.pi
    azimuth = (packed[:, 1] - 128) / 128 * math.pi
    return np.stack((np.sin(polar) * np.sin(azimuth), np.cos(polar), np.sin(polar) * np.cos(azimuth)), axis=1).astype(
        np.float32
    )


def _quat_matrix(q) -> np.ndarray:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float32,
    )


def _vb_semantic(vb, cache: dict, semantic: int) -> np.ndarray | None:
    """Decode one vertex buffer semantic on demand into float32, cached per VB."""
    from dsfforza.formats import vehicle_mesh as vm

    entry = cache.get(vb.uid)
    if entry is None:
        raw = np.frombuffer(vb.data, np.uint8)[: vb.count * vb.stride].reshape(vb.count, vb.stride)
        by_sem = {}
        for e in vb.elements:
            by_sem.setdefault(e.semantic, e)
        entry = {"raw": raw, "elems": by_sem, "dec": {}}
        cache[vb.uid] = entry
    dec = entry["dec"]
    if semantic in dec:
        return dec[semantic]
    e = entry["elems"].get(semantic)
    if e is None:
        dec[semantic] = None
        return None
    fmt, size = vm.COMPONENT_TYPES[e.type]
    dtype = {"h": "<i2", "B": "u1", "e": "<f2"}[fmt]
    block = np.ascontiguousarray(entry["raw"][:, e.offset : e.offset + e.components * size])
    arr = block.view(dtype).reshape(vb.count, e.components).astype(np.float32)
    dec[semantic] = arr
    return arr


def _vb_pos_ao(vb, cache: dict) -> tuple[np.ndarray, np.ndarray | None]:
    """Per-vertex scaled positions (V, 3) and optional AO (V,), computed once per VB."""
    p = _vb_semantic(vb, cache, 0)
    dec = cache[vb.uid]["dec"]
    res = dec.get("_pos_ao")
    if res is None:
        pos_v = p[:, :3] / 4096
        ao_v = p[:, 3] / 4096 if p.shape[1] > 3 else None
        res = (pos_v, ao_v)
        dec["_pos_ao"] = res
    return res


def _vb_normals(vb, cache: dict) -> np.ndarray | None:
    """Per-vertex decoded normals (V, 3) float32, computed once per VB."""
    s5 = _vb_semantic(vb, cache, 5)
    if s5 is None:
        return None
    dec = cache[vb.uid]["dec"]
    nrm_v = dec.get("_nrm")
    if nrm_v is None:
        nrm_v = _decode_normals(s5)
        dec["_nrm"] = nrm_v
    return nrm_v


def _submodel_triangles(mesh, sub, cache: dict, *, fibre=None, positions_only: bool = False):
    """(pos, nrm, uv, ao) per triangle corner of one submodel: (n, 3, ...)."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx[: len(idx) // 3 * 3] + sub.base_vertex
    idx = idx[(idx < vb.count).reshape(-1, 3).all(axis=1).repeat(3)]
    pos_v, ao_v = _vb_pos_ao(vb, cache)
    pos = pos_v[idx].reshape(-1, 3, 3)
    if positions_only:
        return pos, None, None, None
    ao = (ao_v[idx] if ao_v is not None else np.full(len(idx), 0.5, np.float32)).reshape(-1, 3)
    nrm_v = _vb_normals(vb, cache)
    nrm = nrm_v[idx].reshape(-1, 3, 3) if nrm_v is not None else None
    s8 = _vb_semantic(vb, cache, 8)
    uv = s8[idx, :2].reshape(-1, 3, 2) if s8 is not None else np.zeros((len(idx) // 3, 3, 2), np.float32)
    if fibre is not None:
        # s12.w carries the angle about the panel normal in its spherical basis.
        s5 = _vb_semantic(vb, cache, 5)
        s12 = _vb_semantic(vb, cache, 12)
        phi = (s5[idx, 1] - 128) / 128 * math.pi
        a = s12[idx, 3:4]
        axis = np.column_stack((np.cos(phi), np.zeros_like(phi), -np.sin(phi)))
        polar = np.cross(axis, nrm.reshape(-1, 3))
        fibre.append((polar * np.cos(a) + axis * np.sin(a)).reshape(-1, 3, 3))
    return pos, nrm, uv, ao


def _fades_in(mesh, sub, cache: dict) -> bool:
    """Whether every vertex a submodel draws has vertex semantic 9 byte 3 = 2: the wheel's
    speed-blur disc (GLOBAL_Wheel_Blur_SpokeDisc and the ports' copies of it), whose
    programs fade it in with the wheel's speed (opacity 2.5 b - 0.15; SSIC GPCH 21 to 40),
    so it is invisible at rest (issue #221). Byte 3 = 1 is always drawn, 0 fades out."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    s9 = _vb_semantic(vb, cache, 9)
    if s9 is None or s9.shape[1] < 4:
        return False
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx + sub.base_vertex
    idx = idx[idx < vb.count]
    return bool(len(idx)) and bool((s9[idx, 3] == 2).all())


def _face_normals(pos: np.ndarray) -> np.ndarray:
    n = np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    return np.repeat(n[:, None], 3, axis=1).astype(np.float32)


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


def picture_paint(c2, c3, power: float, bias: float, metallic: bool, *, reflection: float = 0.5, stripe=None) -> Paint:
    """Palette entry passed through unchanged, matching GPCH 26 (PixelShader.hlsl:337:
    c44 = g_fresnelpower, c42 = g_fresnelbias with no floor or cap; research/paint-re.md,
    "Fresnel", and research/gui-assets.md, "Paint override experiment")."""
    return Paint(tuple(c2), tuple(c3), power, bias, metallic, reflection=reflection, stripe=stripe)


def paint_colour(stream, full, index: int | None = None) -> Paint:
    """Palette entry `index` as the game draws it (compare renders: entry 0, like the
    probes' `-Palette 0`, so two builds draw the same entry), or for the garage picture
    entry 0, the car's first Forza colour (Sequence 1, the maker's lead colour:
    paint.install keeps Forza's order; research/gui-assets.md, "Paint colour"), with its
    stored GPCH 26 Fresnel power and bias."""
    from dsfforza.convert import paint

    spss = paint.palette_set(stream, full)
    if spss is None or not spss.children:
        return DEFAULT_PAINT
    if index is not None:
        return Paint.entry(paint.spsp_params(stream, spss.children[min(index, len(spss.children) - 1)]))
    params = paint.spsp_params(stream, spss.children[0])
    metallic = "g_vec4TintColour1_Alpha" in params and paint.is_metallic(params)
    try:
        return picture_paint(
            tuple(params["g_vec3TintColour2"][:3]),
            tuple(params["g_vec3TintColour3"][:3]),
            float(params.get("g_fresnelpower", 1.0)),
            float(params.get("g_fresnelbias", 0.0)),
            metallic,
            reflection=float(params.get("g_hCustomReflectionAmount", 0.5)),
            stripe=paint.stripe_colour(params),
        )
    except (KeyError, TypeError):
        return Paint.flat(tuple(int(255 * paint.linear_to_srgb(x)) for x in paint.apparent(params)), metallic)


def _rest_hubs(stream, full, hubs: list) -> list:
    """The hubs where the game draws the wheels of a car at rest: each axle's above its
    hub-table position by the engine's static offset (wheel_clearance.rest_offsets; the
    converter lowers the table by that much, forza2dsf.settle_wheels)."""
    from dsfforza.convert.forza2dsf.wheels import rest_offsets
    from dsfforza.formats.vo3d import VO3D

    if len(hubs) < 2:
        return hubs
    params = VO3D.parse(payload(stream, child(child(full, "NONR"), "VO3D"))).params
    zs = [float(hub[2]) for hub, _ in hubs]
    mid = sum(zs) / len(zs)
    front = [z for z in zs if z > mid] or [max(zs)]
    rear = [z for z in zs if z <= mid] or [min(zs)]
    up = rest_offsets(params, sum(front) / len(front), sum(rear) / len(rear))
    return [(hub + np.float32([0, up["front" if hub[2] > mid else "rear"], 0]), q) for hub, q in hubs]


def load_scene(
    archive: Path | tuple[Path, Path],
    spool_id: int,
    entries=None,
    interior: bool = True,
    entry: str = "exterior",
    mask: int | None = None,
    physical: bool = False,
) -> Scene:
    """The clean exterior (kind 2) with its wheel part on every UPVH hub, and the
    interior (kind 1) without its glass and gauge needles.

    `archive`: a merged `.sp` archive Path, or `(vanilla_sp, car_chunk)` to read the
    car's VEHC entries straight from its `.chnk` file and shared materials/textures
    from `vanilla_sp` without writing a merged shard archive.

    entry "full": the full entry (kind 0) instead, part 0 and the wheel parts at LOD
    mask `mask` (default FULL_MASK; the per-panel damage parts repeat part 0);
    "interior": the interior entry alone, with its glass and needles (the cockpit view).
    physical: materials as their DSF programs draw them (dsf_shading) and every
    triangle's lamp (Scene.lamp, from vertex semantic 9 byte 2 and the full entry's
    light table), for render_compare."""

    from dsfforza.formats import chnk

    if isinstance(archive, tuple):
        vanilla_sp, chunk_path = Path(archive[0]), Path(archive[1])
        with (
            vanilla_sp.open("rb") as v_raw,
            chunk_path.open("rb") as c_raw,
            chnk.mapped_view(v_raw) as v_stream,
            chnk.mapped_view(c_raw) as c_stream,
        ):
            return _load_scene_direct(
                vanilla_sp,
                v_stream,
                chunk_path,
                c_stream,
                interior=interior,
                entry=entry,
                mask=mask,
                physical=physical,
            )
    archive = Path(archive)
    with archive.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        return _load_scene(archive, stream, spool_id, entries, interior, entry, mask, physical)


def _wheel_part_hubs(h, part_ids: list[bytes], *, kind: int) -> dict[int, list[int]]:
    """Only parts named by a wheel record with a valid hub get hub transforms."""
    # UPVH type 2 names the full part at +0x00. The link at +0x3E is an
    # (interior, exterior) pair (research/wheels.md, "Rear wheel parts").
    links = h.lod_links() if kind == 2 else []
    part_hubs: dict[int, list[int]] = {}
    for r in h.records:
        if r.type != 2 or not 0 <= r.wheel < h.counts["wheels"]:
            continue
        if kind == 0:
            uid = r.uid
        else:
            uid = links[r.lod_link][1] if 0 <= r.lod_link < len(links) else None
        if uid in part_ids:
            part_hubs.setdefault(part_ids.index(uid), []).append(r.wheel)
    return part_hubs


def _wheel_instances(hubs, part_hubs, part: int, *, kind: int) -> list:
    # Part indices are local to each MODL. Never apply the full/exterior map
    # to the cabin. A chassis can use tyre materials and 287's exterior gauge
    # uses stride 20 (role 185), so neither identifies a wheel (#950).
    if kind == 1 or part not in part_hubs:
        return []
    return [hubs[i] for i in sorted(set(part_hubs[part]))]


def _silhouette_hubs(stream, full, ext) -> tuple[list, dict[int, list[int]]]:
    """Rest wheel hubs and per-exterior-part hub indices for load_silhouette."""
    from dsfforza.formats import upvh as uv

    h = uv.parse(payload(stream, child(child(full, "NONR"), "UPVH")))
    hubs = [
        (
            np.array(struct.unpack_from("<3f", h.data, h.offsets["wheels"] + i * 0x20), np.float32),
            struct.unpack_from("<4f", h.data, h.offsets["wheels"] + i * 0x20 + 16),
        )
        for i in range(h.counts["wheels"])
    ]
    hubs = _rest_hubs(stream, full, hubs)
    part_ids = uv.modl_part_uids(payload(stream, child(child(ext, "NONR"), "MODL")))
    return hubs, _wheel_part_hubs(h, part_ids, kind=2)


def _parse_vehc_nonr(stream, orig):
    """Parse a VEHC's top-level children and its NONR subtree, leaving MDXN unparsed."""
    from dsfforza.formats.chnk import parse_entry

    vehc = parse_entry(stream, orig, depth=0)
    vehc.children = [parse_entry(stream, c) if c.tag == "NONR" else c for c in vehc.children]
    return vehc


def load_silhouette(archive: Path, spool_id: int) -> Scene:
    """Clean exterior (kind 2) and rest-hub wheels, positions only (no texture or material
    decoding): the minimal Scene needed by coverage()."""
    from dsfforza.formats import chnk
    from dsfforza.formats import vehicle_mesh as vm

    archive = Path(archive)
    with archive.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        root_entries, by_id = _shallow_archive(archive, stream)
        entries = list(root_entries)
        idx0 = by_id[spool_id]
        idx2 = by_id[spool_id + 2000]
        entries[idx0] = full = _parse_vehc_nonr(stream, root_entries[idx0])
        entries[idx2] = ext = _parse_vehc_shallow(stream, root_entries[idx2], need_mesh=True)
        hubs, part_hubs = _silhouette_hubs(stream, full, ext)
    _, mesh = vm.load(archive, idx2, entries)
    cache: dict = {}
    seen: set = set()
    parts_pos: list[np.ndarray] = []
    for p, part in enumerate(mesh.parts):
        subs = [mesh.submodels[n] for lod in part.lods for n in lod.submodels]
        on = _wheel_instances(hubs, part_hubs, p, kind=2)
        for sub in subs:
            key = (sub.vertex_buffer, sub.index_buffer, sub.first_index, sub.index_count, sub.base_vertex)
            if key in seen or (on and _fades_in(mesh, sub, cache)):
                continue
            seen.add(key)
            pos, _, _, _ = _submodel_triangles(mesh, sub, cache, positions_only=True)
            if not len(pos):
                continue
            if on:
                parts_pos.extend(pos @ _quat_matrix(q).T + hub for hub, q in on)
            else:
                parts_pos.append(pos)
    all_pos = np.concatenate(parts_pos).astype(np.float32)
    n = len(all_pos)
    return Scene(
        all_pos,
        np.zeros((n, 3, 3), np.float32),
        np.zeros((n, 3, 2), np.float32),
        np.zeros((n, 3), np.float32),
        np.zeros(n, np.int32),
        [Material("paint", None, np.ones(3, np.float32))],
    )


FULL_MASK = 4  # the full entry's finest detail LOD (masks 4, 8, 16; 1 is the shadow)
# DSF programs' sun specular per unit of g_hSpecularIntensity (and of the fixed terms of
# the shared programs), in this renderer's light. harness/forza_render.FORZA_SPECULAR is
# this times dsf_materials.GLOSS_SPECULAR_SCALE, so a converted gloss trim draws as its
# Forza technique does (research/render-compare.md, "Shading").
DSF_SPECULAR = 25.0

# The paint program (GPCH 14 / 26, GLOBAL_Chassis(_LOD1); research/paint-re.md, "The pixel
# shader"): the sun glint's power, the reflection's Fresnel floor and bias, its multiplier
# (g_fTexMul2.z: ClearDay's vehEnvmapmultiplier), and the paint block's green sRGB-decoded
# (198 / 255), the specular and reflection mask where the texel isn't the shared atlas's
# (the Forza reference).
PAINT_SPECULAR_POWER = 1500.0
PAINT_FRESNEL_MIN, PAINT_FRESNEL_BIAS = 0.025, -0.5
PAINT_ENV_MULTIPLIER = 3.0
PAINT_SPEC_MASK = 0.565


def _marp_params(
    stream, maco
) -> tuple[dict[str, float], dict[str, tuple[float, float, float, float]], dict[str, bytes]]:
    """A MACO's float (type 1), float4 (type 3), and texture UID (type 9) parameters."""
    from dsfforza.convert import dsf_materials as dm

    floats: dict[str, float] = {}
    vec4s: dict[str, tuple[float, float, float, float]] = {}
    tex_uids: dict[str, bytes] = {}
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            param = dm.parse_marp(dm.current(stream, p))
            if param.type == 1 and param.name not in floats:
                floats[param.name] = struct.unpack_from("<f", param.value)[0]
            elif param.type == 3 and param.name not in vec4s and len(param.value) >= 16:
                vec4s[param.name] = struct.unpack_from("<4f", param.value)
            elif param.type == 9 and param.name not in tex_uids and len(param.value) >= 8:
                tex_uids[param.name] = param.value[:8]
    return floats, vec4s, tex_uids


def _chassis_culls_backfaces(stream, maco) -> bool:
    """Require the local chassis MACO's colour passes to agree, independently of shadow state."""
    from dsfforza.convert import decal_shaders, dsf_materials, lamp_shaders

    # Driver.exe 1.04 restores rs_cullmode 2 (D3DCULL_CW) at 0x00BBC491.
    # A type-11 MARP overrides it per pass (LUT 0x00E98600, research/render-compare.md).
    seen = set()
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        header = child(marc, "MARH", None)
        if header is None:
            return False
        technique = int.from_bytes(dsf_materials.current(stream, header)[:4], "little")
        if technique in (decal_shaders.DAMAGED_DEPTH, decal_shaders.CLEAN_DEPTH):
            continue
        if technique not in lamp_shaders.COLOUR_PASSES or technique in seen:
            return False
        seen.add(technique)
        for p in marc.children:
            if p.tag != "MARP":
                continue
            param = dsf_materials.parse_marp(dsf_materials.current(stream, p))
            # Only the default solid state or an explicit CW override is verified here.
            if param.name == "rs_cullmode":
                if param.type != 11 or struct.unpack_from("<I", param.value, 4)[0] != lamp_shaders.RS_CULL_CW:
                    return False
            elif param.type == 11:
                return False
    return seen == lamp_shaders.COLOUR_PASSES


def _optics_from_info(info: dict) -> tuple[str, Optics] | None:
    """Decode (kind, Optics) for a native FORZA_* lamp optics MACO, else None."""
    params = info.get("params", ())
    vec4s = info.get("vec4s", {})
    floats = info.get("floats", {})
    if "g_v4LensFilterScale" in params:
        s = vec4s.get("g_v4LensFilterScale", (1.0, 1.0, 1.0, 0.0))
        b = vec4s.get("g_v4LensFilterBias", (0.0, 0.0, 0.0, 0.0))
        return "optics_mul", Optics("mul", scale=(s[0], s[1], s[2]), bias=(b[0], b[1], b[2]))
    if "g_v4LensFresnel" in params:
        fr = vec4s.get("g_v4LensFresnel", (0.1, 0.4, 1.0, 5.0))
        return "optics_refl", Optics(
            "refl",
            direct=fr[0],
            glancing=fr[1],
            fresnel_scale=fr[2],
            fresnel_power=fr[3],
            fresnel_bias_a=floats.get("g_fLensFresnelBiasA", 0.0),
        )
    if "g_v4BackingGlass" in params:
        bg = vec4s.get("g_v4BackingGlass", (1.0, 1.0, 1.0, 0.3))
        ba = vec4s.get("g_v4BackingAmbient", (0.1, 0.1, 0.1, 0.9))
        bf = vec4s.get("g_v4BackingFresnel", (0.06, 1.0, 0.3, 0.0))
        fl = vec4s.get("g_v4BackingFlags", (0.0, 0.0, 0.0, 0.0))
        gc = vec4s.get("g_v4GlowColor", (0.0, 0.0, 0.0, 0.0))
        gr = vec4s.get("g_v4GlowRunColor", (0.0, 0.0, 0.0, 0.0))
        is_trans = "g_v4GlassAlpha" in params
        ga = vec4s.get("g_v4GlassAlpha", (1.0, 1.0, 0.0, 0.0)) if is_trans else (1.0, 1.0, 0.0, 0.0)
        kind = "optics_glass" if is_trans else "optics_backing"
        mode = "lamp_glass" if is_trans else "backing"
        return kind, Optics(
            mode,
            glass_color=(float(bg[0]), float(bg[1]), float(bg[2]), float(ga[0])),
            paint_scale=float(bg[3]),
            max_opacity=float(ga[1]),
            f0=float(bf[0]),
            fresnel_scalar=float(bf[1]),
            env_dampner=float(bf[2]),
            is_lamp_glass=bf[3] >= 0.5,
            ambient_color=(float(ba[0]), float(ba[1]), float(ba[2])),
            cube_scale=float(ba[3]),
            is_fm4=fl[0] >= 0.5,
            mask_mode=int(round(float(fl[1]))),
            inv_slot_scale=float(fl[2]),
            glow_color=(float(gc[0]), float(gc[1]), float(gc[2])),
            glow_run_color=(float(gr[0]), float(gr[1]), float(gr[2])),
            run_lvl=float(gr[3]),
        )
    if "g_v4CoverGlassColor" in params:
        gc = vec4s.get("g_v4CoverGlassColor", (0.01, 0.01, 0.01, 0.3))
        cp = vec4s.get("g_v4CoverParams", (1.0, 1.0, 0.3141, 0.6))
        cf = vec4s.get("g_v4CoverFlags", (0.0, 0.0, 0.0, 0.0))
        sc = vec4s.get("g_v4CoverSpecColor", (1.0, 1.0, 1.0, 0.0))
        has_v3 = "g_v4CoverEmitParams" in params
        has_v4 = "g_v4CoverSlotL" in params
        ep = vec4s.get("g_v4CoverEmitParams", (0.0, 0.0, 0.0, 0.0)) if has_v3 else (0.0, 0.0, 0.0, 0.0)
        eu = vec4s.get("g_v4CoverEmitUv", (1.0, 1.0, 0.0, 0.0)) if has_v3 else (1.0, 1.0, 0.0, 0.0)
        sl = vec4s.get("g_v4CoverSlotL", (0.0, 0.0, 0.0, 0.0))
        sr = vec4s.get("g_v4CoverSlotR", (0.0, 0.0, 0.0, 0.0))
        iv = vec4s.get("g_v4CoverInvScale", (0.0, 0.0, 0.0, 0.0))
        c0 = vec4s.get("g_v4CoverCol0", (0.0, 0.0, 0.0, 0.0))
        c0r = vec4s.get("g_v4CoverCol0Run", (0.0, 0.0, 0.0, 0.0))
        c1 = vec4s.get("g_v4CoverCol1", (0.0, 0.0, 0.0, 0.0))
        c2 = vec4s.get("g_v4CoverCol2", (0.0, 0.0, 0.0, 0.0))
        c3 = vec4s.get("g_v4CoverCol3", (0.0, 0.0, 0.0, 0.0))
        return "optics_cover", Optics(
            "cover",
            glass_color=gc,
            paint_scale=cp[0],
            max_opacity=cp[1],
            f0=cp[2],
            fresnel_scalar=cp[3],
            is_textured=cf[0] >= 0.5,
            spec_power=max(0.0, floats.get("g_hSpecularPower", 50.0)),
            spec_intensity=max(0.0, floats.get("g_hSpecularIntensity", 0.0)),
            spec_color=(sc[0], sc[1], sc[2]),
            env_dampner=float(cf[1]) if has_v3 else 1.0,
            emit_max=max(0.0, float(ep[0])),
            emit_mid_z=float(ep[1]),
            emit_uv=(float(eu[0]), float(eu[1]), float(eu[2]), float(eu[3])),
            cover_v4=has_v4,
            cover_slot_l=tuple(float(x) for x in sl),
            cover_slot_r=tuple(float(x) for x in sr),
            cover_inv_scale=tuple(float(x) for x in iv),
            cover_col0=(float(c0[0]), float(c0[1]), float(c0[2])),
            cover_col0_run=(float(c0r[0]), float(c0r[1]), float(c0r[2])),
            cover_run_lvl0=float(c0r[3]),
            cover_col1=(float(c1[0]), float(c1[1]), float(c1[2])),
            cover_col2=(float(c2[0]), float(c2[1]), float(c2[2])),
            cover_col3=(float(c3[0]), float(c3[1]), float(c3[2])),
        )
    return None


def dsf_shading(program: str, params: dict[str, float] | None = None) -> Shading:
    """How a DSF material program lights a texel (research/forza-materials.md, "Gloss":
    the vanilla programs disassembled): light x texel plus

    - trim (GLOBAL_Chassis_Simple): 0.01 x tex.G x (R.V)^7.5, no reflection;
    - chassis (<car>_Chassis, the interior's): 0.03 x tex.a x (R.V)^24;
    - chrome: tex.G x (R.V)^150 + env x tex.G, alike at every angle;
    - tyre: tex.G x (R.V)^30 + env x tex.G x 0.5 x max(0.2, 1 - N.V);
    - lights (<car>_Lights and its gloss copies): g_hSpecularIntensity x
      (R.V)^g_hSpecularPower + env x tex.G x g_hReflectionAmount x Fresnel
      (g_hFresnelPower, g_hReflectionFresnelBias), plus tex.a x the lamp's colour;
    - paint (GLOBAL_Chassis(_LOD1)): the palette entry's own terms (_shade_paint)."""
    if program == "paint":
        return Shading(1.0, 0.0, 0.0, 1.0, DSF_SPECULAR, PAINT_SPECULAR_POWER, True, "g", 1.0, "g", paint=True)
    if program == "trim":
        return Shading(1.0, 0.0, 0.0, 1.0, 0.01 * DSF_SPECULAR, 7.5, True, None, 5.0, "g")
    if program == "chrome":
        return Shading(1.0, 1.0, 1.0, 1.0, DSF_SPECULAR, 150.0, True, "g", 5.0, "g")
    if program == "tyre":
        p = params or {}
        return Shading(1.0, 0.2, float(p.get("g_hReflectionAmount", 0.5)), 1.0, DSF_SPECULAR, 30.0, True, "g", 1.0, "g")
    if program in ("lights", "gloss"):
        p = params or {}
        return Shading(
            1.0,
            float(min(1.0, max(0.0, p.get("g_hReflectionFresnelBias", 0.0)))),
            float(max(0.0, p.get("g_hReflectionAmount", 1.0))),
            1.0,
            float(max(0.0, p.get("g_hSpecularIntensity", 1.0))) * DSF_SPECULAR,
            float(max(1.0, p.get("g_hSpecularPower", 150.0))),
            True,
            "g",
            float(max(0.5, p.get("g_hFresnelPower", 1.0))),
        )
    return Shading(1.0, 0.0, 0.0, 1.0, 0.03 * DSF_SPECULAR, 24.0, True, None, 5.0, "a")  # chassis, interior


def _submodel_s9(mesh, sub, cache: dict) -> np.ndarray | None:
    """Vertex semantic 9 per triangle corner of one submodel (n, 3, 4), in
    _submodel_triangles' order; None without it."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    s9 = _vb_semantic(vb, cache, 9)
    if s9 is None:
        return None
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx[: len(idx) // 3 * 3] + sub.base_vertex
    idx = idx[(idx < vb.count).reshape(-1, 3).all(axis=1).repeat(3)]
    return s9[idx].reshape(-1, 3, s9.shape[1])


def light_table(stream, full) -> dict[int, LampInfo]:
    """Light byte (light id + 1) -> its lamp, from the full entry's UPVH light table."""
    from dsfforza.convert import lights

    out = {}
    for row in lights.read_table(payload(stream, child(child(full, "NONR"), "UPVH"))):
        out[row["id"] + 1] = LampInfo(row["flags"] >> 24, (row["flags"] >> 16) & 0xFF)
    return out


def _load_scene_direct(
    vanilla_sp: Path,
    v_stream,
    chunk_path: Path,
    c_stream,
    *,
    interior: bool,
    entry="exterior",
    mask=None,
    physical: bool = False,
) -> Scene:
    """Load a car directly from `(vanilla_sp, chunk_path)` without writing a merged shard."""
    from dsfforza.formats.chnk import read_chunk

    root_entries, _ = _shallow_archive(vanilla_sp, v_stream)
    shared_macos, shared_mats, shared_tex, decoded = _shared(vanilla_sp, v_stream, root_entries)
    chunk_entries = read_chunk(c_stream, 0, depth=0).entries
    lazy_ext = entry == "exterior" and not interior and len(chunk_entries) >= 3
    kinds: dict[int, object] = {}
    deferred: dict[int, object] = {}
    for k in range(min(3, len(chunk_entries))):
        if lazy_ext and k == 0:
            vehc = _parse_vehc_nonr(c_stream, chunk_entries[k])
            chunk_entries[k] = kinds[k] = vehc
            deferred[k] = vehc
        elif lazy_ext and k == 1:
            deferred[k] = chunk_entries[k]
        else:
            vehc = _parse_vehc_shallow(c_stream, chunk_entries[k], need_mesh=True)
            chunk_entries[k] = kinds[k] = vehc
    index = {k: k for k in range(min(3, len(chunk_entries)))}
    return _build_scene(
        chunk_path,
        c_stream,
        chunk_entries,
        kinds,
        index,
        v_stream,
        shared_macos,
        shared_mats,
        shared_tex,
        decoded,
        interior=interior,
        entry=entry,
        mask=mask,
        physical=physical,
        deferred_kinds=deferred,
    )


def _load_scene(
    archive: Path, stream, spool_id: int, entries, interior: bool, entry="exterior", mask=None, physical=False
) -> Scene:
    from dsfforza.formats import upvh as uv
    from dsfforza.formats.chnk import Entry

    deferred: dict[int, Entry] = {}
    if entries is None:
        root_entries, by_id = _shallow_archive(archive, stream)
        entries = list(root_entries)
        kinds: dict[int, Entry] = {}
        index: dict[int, int] = {}
        lazy_ext = entry == "exterior" and not interior
        for kind in (0, 1, 2):
            sid = spool_id + kind * 1000
            if sid in by_id:
                idx = by_id[sid]
                index[kind] = idx
                if lazy_ext and kind == 0:
                    vehc = _parse_vehc_nonr(stream, root_entries[idx])
                    entries[idx] = kinds[kind] = vehc
                    deferred[kind] = vehc
                elif lazy_ext and kind == 1:
                    deferred[kind] = root_entries[idx]
                else:
                    vehc = _parse_vehc_shallow(stream, root_entries[idx], need_mesh=True)
                    entries[idx] = kinds[kind] = vehc
    else:
        kinds = uv.entries_for(stream, entries, spool_id, None)
        index = {k: entries.index(v) for k, v in kinds.items()}
    shared_macos, shared_mats, shared_tex, decoded = _shared(archive, stream, entries)
    return _build_scene(
        archive,
        stream,
        entries,
        kinds,
        index,
        stream,
        shared_macos,
        shared_mats,
        shared_tex,
        decoded,
        interior=interior,
        entry=entry,
        mask=mask,
        physical=physical,
        deferred_kinds=deferred,
    )


_OPTICS_MARP_PARAMS = frozenset(
    {
        "g_v4DecalMode",
        "g_v4TrimMode",
        "g_v4LensFilterScale",
        "g_v4LensFresnel",
        "g_v4CoverGlassColor",
        "g_v4BackingGlass",
    }
)
_GLOBAL_MAT_UIDS = PAINT_UIDS | GLASS_UIDS | INTERIOR_GLASS_UIDS | TRIM_UIDS | TYRE_UIDS | WHEEL_BLUR_UIDS | CHROME_UIDS


def _ensure_maco_parsed(stream, maco):
    from dsfforza.formats.chnk import parse_entry

    if maco.children is None or any(c.tag == "MARC" and c.children is None for c in maco.children):
        return parse_entry(stream, maco)
    return maco


def _build_scene(
    mesh_archive: Path,
    stream,
    entries,
    kinds: dict,
    index: dict[int, int],
    shared_stream,
    shared_macos: dict,
    shared_mats: dict,
    shared_tex: dict,
    decoded: dict,
    *,
    interior: bool,
    entry="exterior",
    mask=None,
    physical: bool = False,
    deferred_kinds: dict | None = None,
) -> Scene:
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats import upvh as uv
    from dsfforza.formats import vehicle_mesh as vm

    texc_entries: dict[bytes, object] = {}
    maco_entries: dict[bytes, object] = {}
    textures: dict[bytes, np.ndarray] = {}
    infos: dict[bytes, dict] = {}
    deferred = dict(deferred_kinds or {})

    def _index_drsp(vehc, *, overwrite: bool) -> None:
        mdxn = child(vehc, "MDXN")
        if mdxn.children is None:
            mdxn = _parse_drsp_shallow(stream, mdxn, need_mesh=False)
            vehc.children = [mdxn if c.tag == "MDXN" else c for c in vehc.children]
        for e in child(mdxn, "DRSP").children:
            if e.tag == "TEXC":
                u = payload(stream, child(e, "UIDC"))[:8]
                if overwrite or u not in texc_entries:
                    texc_entries[u] = e
            elif e.tag == "MACO":
                u = payload(stream, child(e, "MAHE"))[:8]
                if overwrite or u not in maco_entries:
                    maco_entries[u] = e

    # Index already-parsed VEHC DRSPs in ascending kind order (later kind wins, matching 0 < 1 < 2).
    for k, vehc in kinds.items():
        if k not in deferred:
            _index_drsp(vehc, overwrite=True)

    def _load_deferred() -> None:
        if not deferred:
            return
        # Load missing kinds in descending precedence (1 then 0) without overwriting kind 2 entries.
        for k in sorted(deferred, reverse=True):
            raw = deferred.pop(k)
            if raw.children is None:
                vehc = _parse_vehc_shallow(stream, raw, need_mesh=False)
                entries[index[k]] = kinds[k] = vehc
            else:
                vehc = raw
            _index_drsp(vehc, overwrite=False)

    def _shared_mat_info(uid: bytes) -> dict | None:
        info = shared_mats.get(uid)
        if info is not None:
            return info
        with _CACHE_LOCK:
            info = shared_mats.get(uid)
            if info is not None:
                return info
            e = shared_macos.get(uid)
            if e is None:
                return None
            e = _ensure_maco_parsed(shared_stream, e)
            shared_macos[uid] = e
            info = dm.material_info(shared_stream, e)
            shared_mats[uid] = info
            return info

    def _material_info(uid: bytes) -> dict | None:
        info = infos.get(uid)
        if info is not None:
            return info
        e = maco_entries.get(uid)
        if e is None and deferred and uid not in _GLOBAL_MAT_UIDS:
            _load_deferred()
            e = maco_entries.get(uid)
        if e is None:
            return _shared_mat_info(uid)
        e = _ensure_maco_parsed(stream, e)
        maco_entries[uid] = e
        info = dm.material_info(stream, e)
        if physical and dm.material_kind(info) == dm.CHASSIS:
            info["cull_backfaces"] = _chassis_culls_backfaces(stream, e)
        if physical or bool(info["params"] & _OPTICS_MARP_PARAMS):
            info["floats"], info["vec4s"], info["tex_uids"] = _marp_params(stream, e)
        infos[uid] = info
        return info

    def _texc_entry(uid: bytes):
        e = texc_entries.get(uid)
        if e is None and deferred and uid not in shared_tex:
            _load_deferred()
            e = texc_entries.get(uid)
        return e

    def texture_of(uid: bytes):
        info = _material_info(uid)
        if not info or not info["textures"]:
            return None, False
        t = next(iter(info["textures"]))
        te = _texc_entry(t)
        if te is not None:
            if t not in textures:
                textures[t] = _decode_texture(stream, te)
            return textures[t], False
        if t in shared_tex:
            tex = decoded.get(t)
            if tex is None:
                with _CACHE_LOCK:
                    tex = decoded.get(t)
                    if tex is None:
                        tex = decoded[t] = _decode_texture(shared_stream, shared_tex[t])
            return tex, True
        return None, False

    car_paint = paint_colour(stream, kinds[0], 0 if physical else None)
    metallic = car_paint.metallic
    h = uv.parse(payload(stream, child(child(kinds[0], "NONR"), "UPVH")))
    # Models whose type-1 records all have vmask (+0x32) == 0 are hidden at rest
    # by Driver.exe 0088CD83 / 008A456B / 008A3D6E (e.g. FM4 raised pop-up pods
    # when Headlights are off, #122). Skip them in static stowed renders.
    model_vmasks: dict[int, int] = {}
    for r in h.records:
        if r.type == 1 and r.model >= 0:
            model_vmasks[r.model] = model_vmasks.get(r.model, 0) | struct.unpack_from("<H", r.raw, 0x32)[0]
    hidden_models = frozenset(m for m, vm_bits in model_vmasks.items() if vm_bits == 0)
    hubs = []
    for i in range(h.counts["wheels"]):
        o = h.offsets["wheels"] + i * 0x20
        hubs.append(
            (np.array(struct.unpack_from("<3f", h.data, o), np.float32), struct.unpack_from("<4f", h.data, o + 16))
        )
    hubs = _rest_hubs(stream, kinds[0], hubs)
    wheel_kind = 0 if entry == "full" else 2
    part_ids = uv.modl_part_uids(payload(stream, child(child(kinds[wheel_kind], "NONR"), "MODL")))
    part_hubs = _wheel_part_hubs(h, part_ids, kind=wheel_kind)
    paint_lin = np.array(car_paint.c2, np.float32)
    lamp_of = light_table(stream, kinds[0]) if physical else {}

    materials: list[Material] = []
    mat_index: dict = {}

    def weave_texture(info):
        normal_uid = info["tex_uids"]["g_texWeaveMap"]
        if normal_uid not in textures:
            textures[normal_uid] = _decode_texture(stream, _texc_entry(normal_uid))
        return textures[normal_uid]

    def _classify_material(
        uid: bytes, info: dict, name: str, *, inside: bool, wheel: bool
    ) -> tuple[str, Optics | None]:
        optics = _optics_from_info(info)
        if optics is not None:
            return optics
        if uid in PAINT_UIDS:
            return ("metallic" if metallic else "paint"), None
        if uid in GLASS_UIDS or uid in INTERIOR_GLASS_UIDS:
            return "glass", None
        if uid in TRIM_UIDS:
            return "trim", None
        if uid in TYRE_UIDS:
            return "tyre", None
        if uid in WHEEL_BLUR_UIDS:
            return "wheel", None
        if uid in CHROME_UIDS:
            return "chrome", None
        if inside:
            return "interior", None
        if "_lights" in name:
            return "lights", None
        return ("wheel" if wheel else "textured"), None

    def material(uid: bytes, inside: bool, wheel: bool) -> int:
        info = _material_info(uid) or {"path": ""}
        name = info["path"].lower().replace("\\", "/").rsplit("/", 1)[-1]
        kind, opt = _classify_material(uid, info, name, inside=inside, wheel=wheel)
        key = (uid, kind)
        if key not in mat_index:
            if kind == "glass" and not physical and uid not in INTERIOR_GLASS_UIDS:
                tex, packed = None, False
            else:
                tex, packed = texture_of(uid)
            # GPCH 20/33/41/66/96/104 all bind their SSIC diffuse map (0/142 vanilla
            # cars lack a texture on any non-paint, non-glass class). When a synthetic
            # or malformed material has no texture, use neutral white (1, 1, 1) (D3D9
            # unbound-sampler identity), paint_lin for paint, and zero for glass.
            base = {"paint": paint_lin, "metallic": paint_lin, "glass": np.zeros(3, np.float32)}.get(
                kind, np.ones(3, np.float32)
            )
            mat_index[key] = len(materials)
            emit_tex = None
            if opt is not None and opt.mode == "cover" and opt.emit_max > 0.0:
                et_uid = info.get("tex_uids", {}).get("g_texCoverEmitMap")
                et_e = _texc_entry(et_uid) if et_uid is not None else None
                if et_e is not None:
                    if et_uid not in textures:
                        textures[et_uid] = _decode_texture(stream, et_e)
                    emit_tex = textures[et_uid]
            m = Material(
                kind,
                tex,
                np.asarray(base, np.float32),
                packed,
                car_paint if kind in PAINT_KINDS else None,
                optics=opt,
                emit_texture=emit_tex,
                glass_texkill=uid in GLASS_UIDS or uid in INTERIOR_GLASS_UIDS,
            )
            _configure_vehicle_material(m, uid, info, name, texture_of, car_paint, physical=physical)
            if m.trim and m.trim.mode[3]:
                m.weave = weave_texture(info)
            materials.append(m)
        return mat_index[key]

    parts_pos, parts_nrm, parts_uv, parts_ao, parts_mat, parts_in, parts_lamp = [], [], [], [], [], [], []
    parts_wheel, parts_torder = [], []
    fibres = {}
    lamps: list[LampInfo] = []
    lamp_index: dict[int, int] = {}

    def add(pos, nrm, uvs, ao, m, inside=False, s9=None, wheel=False, t_order=-1):
        if not len(pos):
            return
        parts_in.append(np.full(len(pos), inside))
        parts_wheel.append(np.full(len(pos), wheel))
        parts_torder.append(np.full(len(pos), t_order, np.int32))
        parts_pos.append(pos)
        parts_nrm.append(nrm if nrm is not None else _face_normals(pos))
        parts_uv.append(uvs)
        parts_ao.append(ao)
        parts_mat.append(np.full(len(pos), m, np.int32))
        lamp = np.full(len(pos), -1, np.int32)
        if s9 is not None and lamp_of:
            byte = s9[:, :, 2].max(axis=1)
            for b in np.unique(byte[byte > 0]):
                b = int(b)
                if b in lamp_of and b not in lamp_index:
                    lamp_index[b] = len(lamps)
                    lamps.append(lamp_of[b])
                if b in lamp_index:
                    lamp[byte == b] = lamp_index[b]
        parts_lamp.append(lamp)

    if entry == "interior":
        order = (1,) if 1 in index else ()
    elif entry == "full":
        order = (0, 1) if interior and 1 in index else (0,)
    else:
        order = (2, 1) if interior and 1 in index else (2,)
    for kind in order:
        _, mesh = vm.load(mesh_archive, index[kind], entries)
        cache, seen = {}, set()
        for p, part in enumerate(mesh.parts):
            lods = [lod for lod in part.lods if lod.mask == (mask or FULL_MASK)] if kind == 0 else part.lods
            sub_entries = [
                (mesh.submodels[n], sub_idx if ex == 7 else -1)
                for lod in lods
                for sub_idx, (n, ex) in enumerate(zip(lod.submodels, lod.extra))
            ]
            on = _wheel_instances(hubs, part_hubs, p, kind=kind)
            wheel = bool(on)
            if kind == 0 and p != 0 and not wheel:
                continue  # damage panel parts and chassis variants: part 0 again
            for sub, t_order in sub_entries:
                # Include sub.material so twin FORZA_LensMultiply / FORZA_LensReflect submodels
                # sharing one VB/IB slice both stay in the scene.
                key = (
                    sub.vertex_buffer,
                    sub.index_buffer,
                    sub.first_index,
                    sub.index_count,
                    sub.base_vertex,
                    sub.material,
                )
                if key in seen:
                    continue  # parts that list the same geometry (exterior parts 0 and 1)
                seen.add(key)
                if (
                    kind == 1
                    and entry != "interior"
                    and (
                        sub.material in GLASS_UIDS
                        or sub.material in INTERIOR_GLASS_UIDS
                        or mesh.vertex_buffers[sub.vertex_buffer].stride == 20
                    )
                ):
                    continue  # the exterior glass covers the cabin; needles are tiny
                if wheel and _fades_in(mesh, sub, cache):
                    continue  # the speed-blur disc: drawn only as the wheel spins (#221)
                m = material(sub.material, kind == 1, wheel)
                fibre = [] if materials[m].weave is not None else None
                pos, nrm, uvs, ao = _submodel_triangles(mesh, sub, cache, fibre=fibre)
                s9 = _submodel_s9(mesh, sub, cache) if (physical or hidden_models) else None
                # Driver.exe 008A456B / 008A3D6E zeroes g_PanelTransforms[slot] for every
                # vmask==0 model and uploads that exact table to kind 0, kind 1 (0x40), and
                # kind 2 draws (008AA570 / 008A8180), so hidden models stay hidden at rest in kind 1 too.
                if hidden_models and s9 is not None and not wheel:
                    keep = ~np.isin(s9[:, 0, 1], list(hidden_models))
                    if not keep.any():
                        continue
                    if not keep.all():
                        pos = pos[keep]
                        nrm = None if nrm is None else nrm[keep]
                        uvs = uvs[keep]
                        ao = ao[keep]
                        s9 = s9[keep]
                        if fibre:
                            fibre[0] = fibre[0][keep]
                if fibre:
                    fibres[len(parts_pos)] = fibre[0]
                if not physical:
                    s9 = None
                if wheel:
                    for hub, q in on:
                        r = _quat_matrix(q)
                        add(pos @ r.T + hub, None if nrm is None else nrm @ r.T, uvs, ao, m, wheel=True)
                else:
                    add(pos, nrm, uvs, ao, m, kind == 1, s9, t_order=t_order if kind != 1 else -1)
    # Ensure any light_byte referenced by v4 FORZA_LampCover uniform slots is registered in lamps.
    if physical and lamp_of:
        for mat in materials:
            opt = mat.optics
            if opt is not None and opt.cover_v4:
                for sl in (*opt.cover_slot_l, *opt.cover_slot_r):
                    b = int(round(sl))
                    if b > 0 and b in lamp_of and b not in lamp_index:
                        lamp_index[b] = len(lamps)
                        lamps.append(lamp_of[b])
    return Scene(
        np.concatenate(parts_pos).astype(np.float32),
        np.concatenate(parts_nrm).astype(np.float32),
        np.concatenate(parts_uv).astype(np.float32),
        np.concatenate(parts_ao).astype(np.float32),
        np.concatenate(parts_mat),
        materials,
        np.concatenate(parts_in),
        np.concatenate(parts_lamp) if physical else None,
        lamps if physical else None,
        None,
        {
            "hubs": hubs,
            "part_hubs": part_hubs,
            "paint": car_paint,
            "entry": entry,
            "mask": mask,
            "wheel": np.concatenate(parts_wheel),  # (T,): on a wheel part (set on the hubs)
            "lamp_by_byte": dict(lamp_index),
        },
        np.concatenate(parts_torder),
        np.concatenate([fibres[i] if i in fibres else np.zeros_like(p) for i, p in enumerate(parts_pos)])
        if fibres
        else None,
    )


def _configure_vehicle_material(m, uid, info, name, texture_of, car_paint, *, physical):
    if name.endswith("_dials.matxml"):
        from dsfforza.convert.cockpit.interior import alpha_tested_needle

        m.alpha_test = alpha_tested_needle(info)
    if "g_v4TrimMode" in info.get("vec4s", {}):
        from dsfforza.convert import trims

        v = info["vec4s"]
        clip = info["floats"]["g_fAlphaClip"]
        m.name, m.uid, m.program = info["path"], uid, "trim"
        m.kind = "trim_alpha" if clip == 0.0 else "textured"
        m.trim = trims.Surface(
            clip,
            v["g_v4TrimMode"],
            v["g_v4TrimTint"],
            v["g_v4TrimGloss"],
            v["g_v4TrimThread"],
            info["floats"]["g_fTrimReflection"],
            1.0,
        )
        m.alpha_test = clip > 0.0
    elif "g_v4DecalMode" in info.get("vec4s", {}):
        mode = info["vec4s"]["g_v4DecalMode"]
        tint = info["vec4s"]["g_v4DecalTint"]
        spec, power, f0, scalar = info["vec4s"]["g_v4DecalGloss"]
        m.name, m.uid = info["path"], uid
        m.program = "paint" if mode[3] else "decal"
        m.kind = "textured"
        m.paint = car_paint
        m.scale, m.paint_scale = mode[:2]
        m.paint_blend, m.decal = bool(mode[2]), True
        m.ink_tint, m.cube_tint = tint[:3], tint[3]
        m.alpha_test = info["floats"]["g_fAlphaClip"] >= 0
        m.decal_coat = (f0, scalar)
        if not mode[3]:
            m.shading = Shading(1.0, f0, scalar, 1.0, DSF_SPECULAR * spec, power, True)
        elif physical:
            m.shading = Shading(1.0, f0, scalar, 1.0, 0.0, 1.0, True) if m.alpha_test else dsf_shading("paint")
    elif physical:
        _physical(m, uid, info, name, texture_of)


def _physical(m: Material, uid: bytes, info: dict, name: str, texture_of) -> None:
    """Material m as its DSF program draws it (dsf_shading), in place."""
    if m.kind in OPTICS_KINDS or m.kind in OPAQUE_OPTICS_KINDS:
        m.program = "optics"
        m.name, m.uid = info.get("path", ""), uid
        if m.kind in ("optics_backing", "optics_glass"):
            m.emissive = True
        return
    if m.kind in PAINT_KINDS:
        m.program = "paint"
    elif m.kind == "glass":
        m.program = "glass"
    elif m.kind in ("trim", "tyre", "chrome"):
        m.program = m.kind
        if m.kind == "chrome":
            m.texture, m.packed = texture_of(uid)
    elif uid in WHEEL_BLUR_UIDS:
        m.program = "tyre"
    elif name.startswith("forza_wheelrim_"):
        floats = info.get("floats", {})
        m.program = "chassis" if floats.get("g_hSpecAlphaMask", 0.0) >= 0.5 else "gloss"
    elif name.startswith("forza_wheelblur"):
        m.program = "gloss"
    elif "_lights" in name or "g_texDecalNormalMap" in info.get("params", ()):
        floats = info.get("floats", {})
        # The host's Lights material keeps specular 1; its gloss copies (dsf_materials
        # GlossMaterial) take 0.0625 at most.
        m.program = "lights" if floats.get("g_hSpecularIntensity", 1.0) >= 0.5 else "gloss"
        m.emissive = True
    else:
        m.program = "chassis"
        m.cull_backfaces = m.kind == "textured" and info.get("cull_backfaces", False)
    m.name, m.uid = info.get("path", ""), uid
    if m.program != "glass":
        floats = info.get("floats")
        if uid in WHEEL_BLUR_UIDS and not floats:
            floats = {"g_hReflectionAmount": 1.0}
        m.shading = dsf_shading(m.program, floats)


def _srgb_to_linear(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


_U8_F32 = (np.arange(256, dtype=np.float32) / 255).astype(np.float32)
_U8_SRGB_LIN = _srgb_to_linear(_U8_F32).astype(np.float32)


# --- rasteriser ----------------------------------------------------------------------

TILE = 16  # largest tile side, pixels
# TODO(fit, #550): kept only for render_compare (interior=True) and dsff_accel opaque
# parity tests. Driver.exe 1.04 never draws kind 1 and kind 2 together: all vehicle draw
# paths (0x8a8b50, 0x8a8c2e, 0x8a4f42, 0x8a5103, 0x8e6259, 0x8f15b6) map one scalar mask
# (2 -> kind 2, 0x40 -> kind 1, else kind 0), and gui_assets.render_car passes
# interior=False. Default solid cull state is D3DCULL_CW (0x00BBC491, rs_cullmode = 2;
# 100% of vanilla solid shared and kind-2 local MACOs). See research/gui-assets.md.
BACK_FACE_BIAS = 4e-4  # relative depth: about 2 mm at the camera's distance
INTERIOR_BIAS = (2e-3, 3e-2)  # behind glass, elsewhere: about 1.3 cm and 20 cm
INTERIOR_LENS_BIAS = 0.5  # behind lamp glass (kind "lens"): the interior loses to any exterior surface


_MAX_TRI = np.iinfo(np.int64).max


def _top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2):
    """D3D9 top-left fill rule on oriented screen edges so shared edges emit once."""
    sgn = np.where(a < 0, 1.0, -1.0)
    dx0, dy0 = sgn * (cx - bx), sgn * (cy - by)
    dx1, dy1 = sgn * (ax - cx), sgn * (ay - cy)
    dx2, dy2 = sgn * (bx - ax), sgn * (by - ay)
    tl0 = (dy0 > 0) | ((dy0 == 0) & (dx0 < 0))
    tl1 = (dy1 > 0) | ((dy1 == 0) & (dx1 < 0))
    tl2 = (dy2 > 0) | ((dy2 == 0) & (dx2 < 0))
    return ((l0 > 0) | ((l0 == 0) & tl0)) & ((l1 > 0) | ((l1 == 0) & tl1)) & ((l2 > 0) | ((l2 == 0) & tl2))


def _iter_fragments_1x1(sx, sy, sw, x0, y0, area, items, width: int, chunk: int, *, top_left: bool = False):
    """Fast 1D fragment generator for triangles whose pixel bbox is 1x1."""
    for start in range(0, len(items), chunk):
        t = items[start : start + chunk]
        xc = x0[t] + 0.5
        yc = y0[t] + 0.5
        ax, ay, bx, by, cx, cy = sx[t, 0], sy[t, 0], sx[t, 1], sy[t, 1], sx[t, 2], sy[t, 2]
        a = area[t]
        l0 = ((bx - xc) * (cy - yc) - (by - yc) * (cx - xc)) / a
        l1 = ((cx - xc) * (ay - yc) - (cy - yc) * (ax - xc)) / a
        if top_left:
            l2 = ((ax - xc) * (by - yc) - (ay - yc) * (bx - xc)) / a
            f = np.flatnonzero(_top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2))
        else:
            l2 = 1 - l0 - l1
            f = np.flatnonzero((l0 >= 0) & (l1 >= 0) & (l2 >= 0))
        if not len(f):
            continue
        tri = t[f]
        w = l0[f] * sw[tri, 0] + l1[f] * sw[tri, 1] + l2[f] * sw[tri, 2]
        yield y0[tri] * width + x0[tri], w.astype(np.float32), tri


def _iter_fragments(
    sx,
    sy,
    sw,
    width: int,
    height: int,
    chunk: int = 1 << 18,
    *,
    largest_first: bool = False,
    top_left: bool = False,
):
    """Yield `(k, w, t)` fragment chunks for every pixel centre `(x + 0.5, y + 0.5)` inside
    a screen triangle `(T, 3)`. Triangles are cut into power-of-two tiles up to `TILE` pixels;
    1x1 tiles take a direct 1D path without 3D broadcasting."""
    x0 = np.clip(np.ceil(sx.min(axis=1) - 0.5), 0, width).astype(np.intp)
    x1 = np.clip(np.floor(sx.max(axis=1) - 0.5) + 1, 0, width).astype(np.intp)
    y0 = np.clip(np.ceil(sy.min(axis=1) - 0.5), 0, height).astype(np.intp)
    y1 = np.clip(np.floor(sy.max(axis=1) - 0.5) + 1, 0, height).astype(np.intp)
    area = (sx[:, 1] - sx[:, 0]) * (sy[:, 2] - sy[:, 0]) - (sy[:, 1] - sy[:, 0]) * (sx[:, 2] - sx[:, 0])
    drawn = np.flatnonzero((x0 < x1) & (y0 < y1) & (np.abs(area) > 1e-12))
    if not len(drawn):
        return
    sides = [1 << b for b in range(TILE.bit_length())]
    bw, bh = (x1 - x0)[drawn], (y1 - y0)[drawn]
    tw, th = np.ones_like(bw), np.ones_like(bh)
    for side in sides[1:]:
        tw[bw > side // 2] = side
        th[bh > side // 2] = side
    nx, ny = -(-bw // tw), -(-bh // th)
    order = list(reversed(sides)) if largest_first else sides
    for side_w in order:
        for side_h in order:
            sel = np.flatnonzero((tw == side_w) & (th == side_h))
            if not len(sel):
                continue
            if side_w == 1 and side_h == 1:
                yield from _iter_fragments_1x1(sx, sy, sw, x0, y0, area, drawn[sel], width, chunk, top_left=top_left)
                continue
            count = nx[sel] * ny[sel]
            item = np.repeat(drawn[sel], count)
            local = np.arange(len(item), dtype=np.intp) - np.repeat(np.cumsum(count) - count, count)
            item_nx = np.repeat(nx[sel], count)
            item_x = x0[item] + (local % item_nx) * side_w
            item_y = y0[item] + (local // item_nx) * side_h
            step = max(1, chunk // (side_w * side_h))
            cols = np.arange(side_w, dtype=np.intp)[:, None]
            rows = np.arange(side_h, dtype=np.intp)[:, None]
            for start in range(0, len(item), step):
                t = item[start : start + step]
                x = cols + item_x[start : start + step]  # (side_w, n)
                y = rows + item_y[start : start + step]  # (side_h, n)
                xc = np.where(x < x1[t], x + 0.5, np.nan)[None]  # (1, side_w, n)
                yc = np.where(y < y1[t], y + 0.5, np.nan)[:, None]  # (side_h, 1, n)
                ax, ay, bx, by, cx, cy = sx[t, 0], sy[t, 0], sx[t, 1], sy[t, 1], sx[t, 2], sy[t, 2]
                a = area[t]
                l0 = ((bx - xc) * (cy - yc) - (by - yc) * (cx - xc)) / a
                l1 = ((cx - xc) * (ay - yc) - (cy - yc) * (ax - xc)) / a
                if top_left:
                    l2 = ((ax - xc) * (by - yc) - (ay - yc) * (bx - xc)) / a
                    f = np.flatnonzero(_top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2))
                else:
                    l2 = 1 - l0 - l1
                    f = np.flatnonzero((l0 >= 0) & (l1 >= 0) & (l2 >= 0))
                if not len(f):
                    continue
                f32 = f.astype(np.int32)
                nt = np.int32(len(t))
                r, rest = np.divmod(f32, np.int32(side_w) * nt)
                c, n = np.divmod(rest, nt)
                tri = t[n]
                w = l0.ravel()[f] * sw[tri, 0] + l1.ravel()[f] * sw[tri, 1] + l2.ravel()[f] * sw[tri, 2]
                yield y[r, n] * width + x[c, n], w.astype(np.float32), tri


def _fragments(sx, sy, sw, width: int, height: int, chunk: int = 1 << 18, *, top_left: bool = False):
    """Every pixel centre (x + 0.5, y + 0.5) inside a screen triangle (T, 3):
    (pixel index y * width + x, 1 / z there, triangle index)."""
    from dsfforza import _accel

    fast = _accel.car_render_fragments(sx, sy, sw, width, height, top_left=top_left)
    if fast is not None:
        return fast
    ks, ws, ts = [], [], []
    for k, w, t in _iter_fragments(sx, sy, sw, width, height, chunk, top_left=top_left):
        ks.append(k)
        ws.append(w)
        ts.append(t)
    if not ks:
        empty = np.zeros(0, np.int64)
        return empty, np.zeros(0, np.float32), empty
    return np.concatenate(ks), np.concatenate(ws), np.concatenate(ts)


def _commit_z_f32(depth: np.ndarray, tri: np.ndarray, fk: np.ndarray, fw: np.ndarray, ft: np.ndarray) -> None:
    """Stream float32 fragments into (depth, tri), breaking ties by smallest triangle index."""
    old = depth[fk]
    np.maximum.at(depth, fk, fw)
    win = fw == depth[fk]
    if not win.any():
        return
    wk, wf, wt, wold = fk[win], fw[win], ft[win], old[win]
    improved = wf > wold
    if improved.any():
        tri[wk[improved]] = _MAX_TRI
    np.minimum.at(tri, wk, wt)


def _raster_opaque(
    scene: Scene,
    view: _View,
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    depth: np.ndarray,
    tri: np.ndarray,
    *,
    has_alpha_test: bool,
    bias_ctx=None,
) -> None:
    """Stream opaque triangles `tri_ids` into `(depth, tri)` largest-tiles-first with early z-reject."""
    if not len(tri_ids):
        return
    from dsfforza import _accel

    if not has_alpha_test:
        if _accel.car_render_opaque(
            sx,
            sy,
            sw,
            tri_ids,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            return
    else:
        alpha_textures = [m.texture if (m.alpha_test and m.texture is not None) else None for m in scene.materials]
        if _accel.car_render_opaque_alpha(
            sx,
            sy,
            sw,
            tri_ids,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            scene.uv,
            scene.mat,
            alpha_textures,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            return
        tested = np.array([t is not None for t in alpha_textures])
        is_at = tested[scene.mat[tri_ids]]
        non_at = tri_ids[~is_at]
        if len(non_at) and _accel.car_render_opaque(
            sx,
            sy,
            sw,
            non_at,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            tri_ids = tri_ids[is_at]
            if not len(tri_ids):
                return
    for fk, fw, local_t in _iter_fragments(
        sx[tri_ids], sy[tri_ids], sw[tri_ids], view.width, view.height, largest_first=True
    ):
        ft = tri_ids[local_t]
        fw = np.where(back[ft], fw * (1 - BACK_FACE_BIAS), fw)
        if bias_ctx is not None:
            glass_w, lens_w, behind_lamp = bias_ctx
            bias = np.where(glass_w[fk] > fw, INTERIOR_BIAS[0], INTERIOR_BIAS[1])
            bias = np.where((lens_w[fk] > fw) | ((glass_w[fk] > fw) & behind_lamp[fk]), INTERIOR_LENS_BIAS, bias)
            # Preserve the double-precision product, then compare and tie-break
            # at buffer precision so a fragment equals its own stored depth (#320).
            fw = (fw * (1 - bias)).astype(depth.dtype)
        keep = fw >= depth[fk]
        if not keep.any():
            continue
        fk, fw, ft = fk[keep], fw[keep], ft[keep]
        if has_alpha_test:
            fk, fw, ft = _alpha_cut(scene, view, sx, sy, sw, fk, fw, ft)
            if not len(fk):
                continue
        _commit_z_f32(depth, tri, fk, fw, ft)


def _nearest(k, w, t, size: int):
    """Per pixel the fragment with the largest float32 1 / z (the earliest triangle
    among equals): (depth (size,), triangle (size,), -1 where none)."""
    depth = np.full(size, -np.inf, np.float32)
    w = np.asarray(w, dtype=depth.dtype)
    np.maximum.at(depth, k, w)
    win = w == depth[k]
    tri = np.full(size, np.iinfo(np.int64).max, np.int64)
    np.minimum.at(tri, k[win], t[win])
    tri[tri == np.iinfo(np.int64).max] = -1
    return depth, tri


# --- shading -------------------------------------------------------------------------


_ENV_SKY_DELTA = ENV_ZENITH - ENV_HORIZON
_ENV_FLOOR_DELTA = ENV_FLOOR_FAR - ENV_GROUND
_SOFTBOX_SPAN = SOFTBOX_EDGE[1] - SOFTBOX_EDGE[0]


def _environment(d: np.ndarray) -> np.ndarray:
    """Radiance arriving from direction d (N, 3), world frame (+y up): a soft
    studio sky over a dark floor."""
    y = d[:, 1:2]
    s = np.sqrt(np.clip(y, 0, 1))
    fl = np.clip(1 + y * 4, 0, 1)
    t = np.clip((y + 0.02) / 0.08, 0, 1)
    t = t * t * (3 - 2 * t)
    # A soft box above and beyond the car (as the camera sees it): the bright streak
    # bonnets and roofs show.
    box = np.clip((d @ SOFTBOX_DIR - SOFTBOX_EDGE[0]) / _SOFTBOX_SPAN, 0, 1)[:, None]
    out = ENV_GROUND + _ENV_FLOOR_DELTA * fl
    out *= 1 - t
    sky = ENV_HORIZON + _ENV_SKY_DELTA * s
    sky *= t
    out += sky
    out += SOFTBOX * box * box * (3 - 2 * box)
    return out


def _sample_raw(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    h, w = tex.shape[:2]
    x = np.clip(((uv[:, 0] % 1) * w).astype(np.int64), 0, w - 1)
    y = np.clip(((uv[:, 1] % 1) * h).astype(np.int64), 0, h - 1)
    return tex[y, x]


def _sample_clamp(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    h, w = tex.shape[:2]
    x = np.clip((np.clip(uv[:, 0], 0.0, 1.0) * w).astype(np.int64), 0, w - 1)
    y = np.clip((np.clip(uv[:, 1], 0.0, 1.0) * h).astype(np.int64), 0, h - 1)
    vals = tex[y, x]
    return _U8_F32[vals] if vals.dtype == np.uint8 else vals


def _sample(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    vals = _sample_raw(tex, uv)
    return _U8_F32[vals] if vals.dtype == np.uint8 else vals


def _basis_from_fwd(fwd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(right, up) basis matching np.cross(fwd, [0, 1, 0]) / norm and np.cross(right, fwd)."""
    fx, fy, fz = float(fwd[0]), float(fwd[1]), float(fwd[2])
    rx0, rz0 = -fz, fx
    rn = math.sqrt(rx0 * rx0 + rz0 * rz0)
    rx, ry, rz = rx0 / rn, 0.0 / rn, rz0 / rn
    right = np.array([rx, ry, rz], dtype=np.float64)
    up = np.array([ry * fz - rz * fy, rz * fx - rx * fz, rx * fy - ry * fx], dtype=np.float64)
    return right, up


class _View:
    def __init__(self, scene: Scene, camera: Camera, width: int, height: int, box=None):
        """box: the (lo, hi) corners to frame instead of the scene's own (render_compare
        frames our car and Forza's alike)."""
        if box is None:
            lo, hi = scene.bounds()
        else:
            lo, hi = (np.asarray(c, np.float64) for c in box)
        self.centre = (lo + hi) / 2
        diff = hi - lo
        length = float(max(diff))
        self.width, self.height = width, height
        self.ground = float(lo[1])
        self.lo, self.hi = lo, hi
        if camera.eye is not None:
            self.eye = np.asarray(camera.eye, np.float64)
            self.fwd = np.asarray(camera.look, np.float64) / np.linalg.norm(camera.look)
            self.eye_dir = -self.fwd
            self.right, self.up = _basis_from_fwd(self.fwd)
            self.focal = width / 2 / math.tan(math.radians(camera.fov) / 2)
            return
        ya, pa = math.radians(camera.yaw), math.radians(camera.pitch)
        # DSF: +z forward, +y up, +x the car's left: the camera on the front right.
        cpa = math.cos(pa)
        self.eye_dir = np.array([-math.sin(ya) * cpa, math.sin(pa), math.cos(ya) * cpa], dtype=np.float64)
        dist = camera.distance * length
        self.eye = self.centre + self.eye_dir * dist
        self.fwd = -self.eye_dir
        self.right, self.up = _basis_from_fwd(self.fwd)
        # Field of view: the car's bounding sphere fills the frame's width.
        radius = float(np.linalg.norm(diff)) / 2
        self.focal = width / 2 / math.tan(math.asin(min(0.99, radius / dist)))

    def project(self, p: np.ndarray):
        d = p - self.eye
        z = (d[..., 0] * self.fwd[0] + d[..., 1] * self.fwd[1]) + d[..., 2] * self.fwd[2]
        xr = (d[..., 0] * self.right[0] + d[..., 1] * self.right[1]) + d[..., 2] * self.right[2]
        yu = (d[..., 0] * self.up[0] + d[..., 1] * self.up[1]) + d[..., 2] * self.up[2]
        x = self.width / 2 + self.focal * xr / z
        y = self.height / 2 - self.focal * yu / z
        return x, y, z

    def rays(self, k: np.ndarray) -> np.ndarray:
        """Unit view rays (eye to pixel centre) for pixel indices k."""
        px = (k % self.width + 0.5 - self.width / 2) / self.focal
        py = -(k // self.width + 0.5 - self.height / 2) / self.focal
        d = self.fwd[None] + px[:, None] * self.right[None] + py[:, None] * self.up[None]
        return d / np.linalg.norm(d, axis=1, keepdims=True)


def _light(view: _View) -> np.ndarray:
    """The key light, turned with the camera so it always comes from its upper left."""
    lx, ly, lz = KEY_LIGHT
    d = lx * view.right + ly * np.array([0.0, 1.0, 0.0]) + lz * view.eye_dir
    return d / np.linalg.norm(d)


def _barycentrics(view: _View, sx, sy, sw, k: np.ndarray, tri: np.ndarray) -> np.ndarray:
    """Perspective-correct barycentrics (n, 3) of pixels k on triangles tri."""
    px, py = (k % view.width) + 0.5, (k // view.width) + 0.5
    ax, ay, bx, by, cx, cy = sx[tri, 0], sy[tri, 0], sx[tri, 1], sy[tri, 1], sx[tri, 2], sy[tri, 2]
    a = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / a
    l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / a
    lam = np.stack((l0, l1, 1 - l0 - l1), axis=1) * sw[tri]
    lam /= np.maximum(lam.sum(axis=1, keepdims=True), 1e-12)
    return lam


def _surface(scene: Scene, view: _View, sx, sy, sw, k: np.ndarray, tri: np.ndarray):
    """Interpolated attributes at pixels k on triangles tri: (normal, uv, ao, view ray)."""
    from dsfforza import _accel

    fast = _accel.car_render_surface(
        sx,
        sy,
        sw,
        scene.nrm,
        scene.uv,
        scene.ao,
        k,
        tri,
        view.fwd,
        view.right,
        view.up,
        view.width,
        view.height,
        view.focal,
    )
    if fast is not None:
        return fast
    lam = _barycentrics(view, sx, sy, sw, k, tri)
    l0, l1, l2 = lam[:, 0:1], lam[:, 1:2], lam[:, 2:3]
    nt = scene.nrm[tri]
    n = (l0 * nt[:, 0] + l1 * nt[:, 1]) + l2 * nt[:, 2]
    n /= np.maximum(np.sqrt((n[:, 0] ** 2 + n[:, 1] ** 2) + n[:, 2] ** 2)[:, None], 1e-9)
    ut = scene.uv[tri]
    uv = (l0 * ut[:, 0] + l1 * ut[:, 1]) + l2 * ut[:, 2]
    at = scene.ao[tri]
    ao = (lam[:, 0] * at[:, 0] + lam[:, 1] * at[:, 1]) + lam[:, 2] * at[:, 2]
    ray = view.rays(k)
    # Double-sided: the normal faces the camera.
    flip = ((n[:, 0] * ray[:, 0] + n[:, 1] * ray[:, 1]) + n[:, 2] * ray[:, 2]) > 0
    n[flip] *= -1
    return n, uv, ao, ray


@dataclass(frozen=True)
class Lighting:
    """The light a frame is shaded in: scales of the environment (sky and reflections),
    the sky ambient and the key light, the lamps that are on (a Lua light mask: 1
    Headlights, 2 Brakes, 4 DaytimeRunning; lights.lamp_level), and how the frame is
    shown: the garage pictures' tone (exposure None) or the game's post chain with the
    mood's exposure e and white W (research/lights-re.md, "The tone map and exposure")."""

    name: str = "day"
    env: float = 1.0
    ambient: float = 1.0
    key: float = 1.0
    lamps: int = 0
    exposure: float | None = None
    white: float = 5.0
    # Garage studio authored parameters (defaults preserve DAY / DAY_LIT / DARK bit-for-bit):
    spec: float | None = None  # specular scale; defaults to key when None
    tint: tuple[float, float, float] = (1.0, 1.0, 1.0)  # linear studio white balance
    gamma: float = 1.0  # linear contrast power before sRGB
    ground: float = 1.0  # ground-ambient multiplier
    haze: float = 1.0  # glass-haze multiplier
    ao_direct: bool = False  # GPCH 26 occlusion: amb = ao, dir = 1 + 0.66 * (ao - 1)


DAY = Lighting()
# Garage pictures only (authored domain, validated held out across five prefix-grouped
# folds on all 142 vanilla cards and the 103-card strict split; research/gui-assets.md,
# "Studio search"). Five-fold held-out RGB / tone MAE at 1000x1000: all 142 .18163 / .14772
# (vs .20405 / .21658 old studio, .23096 / .19463 DAY_LIT, .20125 / .21763 unlit; beats all
# three baselines in 5/5 folds); strict 103 .18323 / .13735 (vs .19785 / .21202 old studio,
# .22329 / .18287 DAY_LIT, .20087 / .21442 unlit; beats all three in 5/5 folds).
# Full-142 fit from tools/re/garage_tone_heldout.py:
# w_sky=0.4000, w_key=1.1500, w_spec=1.6562, w_env=2.0000, tint=(1.3175, 1, 0.6800), gamma=1.2500.
GARAGE_STUDIO = Lighting(
    "garage",
    env=2.0,
    ambient=round(0.4 / SKY_AMBIENT, 6),
    key=round(1.15 / KEY_POWER, 6),
    spec=1.6562,
    tint=(1.3175, 1.0, 0.68),
    gamma=1.25,
    ground=0.0,
    haze=0.0,
    ao_direct=True,
)
# ClearDay with the running lights, as every car drives in free roam. Its exposure: e
# measured 1.64 to 1.75 in day frames (La 0.15 to 0.19); maxluminance 5.
DAY_LIT = Lighting("day_lit", lamps=4, exposure=1.7)
# The story's darkest mood, LastChapter (moods.lua; DSF has no night): directional light 0.21
# against ClearDay's 3, ambient about 1.4 times ClearDay's, vehEnvmapmultiplier 1.5 against 3;
# the running lights; middlegrey 1, HDRTonemapOffset 1 (so e = 1 at any La), maxluminance 2.
DARK = Lighting("dark", 0.5, 1.4, 0.07, 4, exposure=1.0, white=2.0)
LIGHTINGS = {lt.name: lt for lt in (DAY, DAY_LIT, DARK)}

# The game's colour grade (PostProcessing.fx: a 16^3 LUT after the Reinhard curve; node [r, g, b]
# at input (r, g, b) / 15, output display linear): ClearDay's is a 16 x 16 x 16 A8R8G8B8 DDS in
# media/SfxMisc.fchunk, the chunk with UID GRADE_UID (research/paint-re.md, "The grade"), read
# from DSF_GAME_DIR; without the game, src/dsfforza/data/paint_grade.json, a fit of it from dumped frames
# (within 10 / 255). The story's dark mood uses grade 7, not traced; it is drawn with ClearDay's.
GRADE_UID = bytes.fromhex("0012e109a4d88c2d")
GRADE_FIT = REPO / "src" / "dsfforza" / "data" / "paint_grade.json"


@functools.cache
def grade_lut() -> np.ndarray:
    """The grade as [r, g, b, 3] float32: the game's, else the fit (shared with paint.grade_lut)."""
    from dsfforza.convert import paint

    return paint.grade_lut().astype(np.float32)


def grade(c: np.ndarray) -> np.ndarray:
    """Trilinear lookup of colours c (..., 3) in 0..1 in the grade."""
    lut = grade_lut()
    n = lut.shape[0] - 1
    x = np.clip(np.asarray(c, np.float32), 0, 1) * n
    i0 = np.minimum(np.floor(x).astype(int), n - 1)
    f = x - i0
    out = np.zeros(x.shape, np.float32)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (f[..., 0] if dr else 1 - f[..., 0]) * (f[..., 1] if dg else 1 - f[..., 1])
                w = w * (f[..., 2] if db else 1 - f[..., 2])
                out += w[..., None] * lut[i0[..., 0] + dr, i0[..., 1] + dg, i0[..., 2] + db]
    return out


REC709 = np.array([0.2125, 0.7154, 0.0721], np.float32)


def tonemap(colour: np.ndarray, e: float, white: float) -> np.ndarray:
    """The game's Reinhard (PostProcessing.fx): c x e (1 + e L / W^2) / (1 + e L)."""
    lum = colour @ REC709
    return colour * (e * (1 + e * lum / white**2) / (1 + e * lum))[..., None]


def display(colour: np.ndarray, lighting: Lighting = DAY) -> np.ndarray:
    """Display-linear colour (0..1) of shade()'s linear colour in this lighting: the garage
    studio balance and contrast (GARAGE_STUDIO), the compare harness's linear DAY exposure,
    or the game's tone map and colour grade (bloom and grain left out)."""
    if lighting.exposure is None:
        if lighting.tint != (1.0, 1.0, 1.0) or lighting.gamma != 1.0:
            out = np.maximum(colour * np.asarray(lighting.tint, np.float32), 0.0)
            if lighting.gamma != 1.0:
                out = np.power(out, np.float32(lighting.gamma))
            return np.clip(out, 0.0, 1.0)
        return np.clip(colour * EXPOSURE, 0, 1)
    return grade(tonemap(colour, lighting.exposure, lighting.white))


def dsf_lamp_rgb(lamps: list[LampInfo] | None, lighting: Lighting) -> np.ndarray | None:
    """(L, 3) linear colour each lamp's texel of alpha 1 adds in this light, as the game
    uploads it: vehColourBoost x colour x level (research/lights-re.md)."""
    from dsfforza.convert import lights

    if not lamps:
        return None
    rgb = []
    for lp in lamps:
        colour = np.array(lights.LAMP_COLOUR.get(lp.colour, lights.LAMP_COLOUR[lights.WHITE]))
        if lp.reference_tint is not None:
            # Replace chromaticity only. An HDR shader colour already
            # contains Forza's gain. Preserve the DSF palette peak (#841).
            peak = max(lp.reference_tint)
            colour = np.array(lp.reference_tint) * (colour.max() / peak if peak > 0 else 0)
        rgb.append(lights.VEH_COLOUR_BOOST * colour * lights.lamp_level(lp.type, lighting.lamps))
    return np.array(rgb, np.float32)


@dataclass
class Frame:
    """One view rasterised: per pixel the nearest opaque triangle (tri, -1 for none) and
    its 1 / z (depth), and up to `layers` see-through layers in front of it (pixels,
    triangles), nearest first. tri and the layers are the ID buffer."""

    view: _View
    sx: np.ndarray
    sy: np.ndarray
    sw: np.ndarray
    depth: np.ndarray
    tri: np.ndarray
    layers: list


def _alpha_cut(scene: Scene, view: _View, sx, sy, sw, k, w, t):
    """Drop the fragments of alpha-tested materials on texels with alpha under 0.5."""
    tested = np.array([m.alpha_test and m.texture is not None for m in scene.materials])
    if not tested.any():
        return k, w, t
    sel = np.flatnonzero(tested[scene.mat[t]])
    if not len(sel):
        return k, w, t
    lam = _barycentrics(view, sx, sy, sw, k[sel], t[sel])
    uv = np.einsum("nc,nci->ni", lam, scene.uv[t[sel]])
    drop = np.zeros(len(sel), bool)
    mats = scene.mat[t[sel]]
    for m in np.unique(mats):
        on = mats == m
        drop[on] = _sample(scene.materials[m].texture, uv[on])[:, 3] < 0.5
    keep = np.ones(len(k), bool)
    keep[sel[drop]] = False
    return k[keep], w[keep], t[keep]


# DSF GLOBAL_Glass / _LOD1 / _LOD5 pixel shader (GPCH 47/55/60/61/62/63,
# Vehicles_Functions.hlsl:93): add_pp r1, r0.z, -0.01; texkill r1 on sRGB-decoded
# g_texDiffuseMap (00122b77dffa1227, DDS dwCaps 0x409008 & 0x8000). Discards intact
# state-0 interior crack/shard overlay fragments (blue == 0) and shattered holes.
GLASS_TEXKILL_THRESHOLD = 0.01


def _glass_texkill(scene: Scene, view: _View, sx, sy, sw, k, w, t):
    """Drop GLOBAL_Glass* fragments whose linearised blue texel fails DSF's texkill."""
    if not len(k):
        return k, w, t
    tested = np.array([m.glass_texkill and m.texture is not None for m in scene.materials])
    if not tested.any():
        return k, w, t
    sel = np.flatnonzero(tested[scene.mat[t]])
    if not len(sel):
        return k, w, t
    lam = _barycentrics(view, sx, sy, sw, k[sel], t[sel])
    uv = np.einsum("nc,nci->ni", lam, scene.uv[t[sel]])
    drop = np.zeros(len(sel), bool)
    mats = scene.mat[t[sel]]
    for m in np.unique(mats):
        on = mats == m
        raw = _sample_raw(scene.materials[m].texture, uv[on])[:, 2]
        blue = _U8_SRGB_LIN[raw] if raw.dtype == np.uint8 else _srgb_to_linear(raw)
        drop[on] = blue < GLASS_TEXKILL_THRESHOLD
    if not drop.any():
        return k, w, t
    keep = np.ones(len(k), bool)
    keep[sel[drop]] = False
    return k[keep], w[keep], t[keep]


def rasterize(scene: Scene, view: _View, layers: int = 2) -> Frame:
    """The frame's ID buffer: nearest opaque triangle per pixel and the see-through
    layers in front of it."""
    from dsfforza import _accel

    width, height = view.width, view.height
    proj = _accel.car_render_project(
        scene.pos, scene.nrm, view.eye, view.fwd, view.right, view.up, width, height, view.focal
    )
    if proj is not None:
        sx, sy, sw, ok, back = proj
    else:
        sx, sy, sz = view.project(scene.pos)
        ok = sz.min(axis=1) > 1e-3
        sw = np.where(ok[:, None], 1 / np.maximum(sz, 1e-3), 0)
        # The two-sided fallback uses vertex normals for its depth bias. Materials
        # with known culling use projected winding below, independent of normals.
        centre = ((scene.pos[:, 0] + scene.pos[:, 1]) + scene.pos[:, 2]) / np.float32(3.0)
        nmean = ((scene.nrm[:, 0] + scene.nrm[:, 1]) + scene.nrm[:, 2]) / np.float32(3.0)
        cd = centre - view.eye
        back = ((nmean[:, 0] * cd[:, 0] + nmean[:, 1] * cd[:, 1]) + nmean[:, 2] * cd[:, 2]) > 0
    size = width * height
    glass = scene.transparent
    is_optics_mat = np.array([m.kind in OPTICS_KINDS for m in scene.materials])
    is_trim_alpha = np.array([m.kind == "trim_alpha" for m in scene.materials])
    has_optics = bool(is_optics_mat.any() or is_trim_alpha.any())
    is_forza_trans = np.array([m.forza_lamp is not None and m.kind in TRANSPARENT_KINDS for m in scene.materials])
    has_forza_trans = bool(is_forza_trans.any())
    opaque_cull = np.array([m.cull_backfaces for m in scene.materials])
    has_opaque_cull = bool(opaque_cull.any())
    opaque_keep = ok & ~glass
    glass_keep = ok & glass
    # Native FORZA_* lamp optics shaders, alpha-blended grilles (Forza bucket 0x29), and Forza
    # race lens/cover layers render with D3DCULL_CW (rs_cullmode = 2): CCW front-facing meshes
    # have negative signed area in Y-down screen space.
    if has_optics or has_forza_trans or has_opaque_cull:
        proj_area = (sx[:, 1] - sx[:, 0]) * (sy[:, 2] - sy[:, 0]) - (sy[:, 1] - sy[:, 0]) * (sx[:, 2] - sx[:, 0])
        cull_mat = is_optics_mat | is_trim_alpha | is_forza_trans
        glass_keep &= ~(cull_mat[scene.mat] & (proj_area >= 0))
        if has_opaque_cull:
            single = opaque_cull[scene.mat] & ~glass
            opaque_keep &= ~(single & (proj_area >= 0))
            back = back & ~single  # no BACK_FACE_BIAS on surviving front faces
    opaque_t = np.flatnonzero(opaque_keep)
    glass_t = np.flatnonzero(glass_keep)
    gk, gw, gt = _fragments(
        sx[glass_t], sy[glass_t], sw[glass_t], width, height, top_left=has_optics or has_forza_trans
    )
    gk, gw, gt = _glass_texkill(scene, view, sx, sy, sw, gk, gw, glass_t[gt])
    has_alpha_test = any(m.alpha_test and m.texture is not None for m in scene.materials)
    depth = np.full(size, -np.inf, np.float32)
    tri = np.full(size, _MAX_TRI, np.int64)
    has_inside = scene.inside is not None and bool(scene.inside.any()) and not bool(scene.inside.all())
    if has_inside:
        ext_t = opaque_t[~scene.inside[opaque_t]]
        int_t = opaque_t[scene.inside[opaque_t]]
        _raster_opaque(scene, view, sx, sy, sw, ext_t, back, depth, tri, has_alpha_test=has_alpha_test)
        kinds = np.array([m.kind for m in scene.materials])[scene.mat[gt]]
        glass_w = np.full(size, -np.inf, np.float32)
        np.maximum.at(glass_w, gk[kinds == "glass"], gw[kinds == "glass"])
        lens_w = np.full(size, -np.inf, np.float32)
        is_lens = (kinds == "lens") | np.isin(kinds, OPTICS_KINDS)
        np.maximum.at(lens_w, gk[is_lens], gw[is_lens])
        ext = np.where(tri < _MAX_TRI, tri, -1)
        lamp_mat = np.array(
            [m.emissive or m.forza_lamp is not None or m.kind in OPAQUE_OPTICS_KINDS for m in scene.materials] + [False]
        )
        behind_lamp = lamp_mat[np.where(ext >= 0, scene.mat[np.maximum(ext, 0)], -1)]
        _raster_opaque(
            scene,
            view,
            sx,
            sy,
            sw,
            int_t,
            back,
            depth,
            tri,
            has_alpha_test=has_alpha_test,
            bias_ctx=(glass_w, lens_w, behind_lamp),
        )
    else:
        _raster_opaque(scene, view, sx, sy, sw, opaque_t, back, depth, tri, has_alpha_test=has_alpha_test)
    tri[tri == _MAX_TRI] = -1
    peel_layers = max(layers, 4) if has_forza_trans else layers
    out = _peel_transparent(scene, gk, gw, gt, depth, size, peel_layers, has_optics=has_optics)
    return Frame(view, sx, sy, sw, depth, tri, out)


def _peel_simple(gk: np.ndarray, gw: np.ndarray, gt: np.ndarray, size: int, layers: int) -> list:
    out = []
    for _ in range(layers):
        if not len(gk):
            break
        gdepth, gtri = _nearest(gk, gw, gt, size)
        on = np.flatnonzero(gtri >= 0)
        if not len(on):
            break
        out.append((on, gtri[on]))
        behind = gw < gdepth[gk] * (1 - 1e-4)
        gk, gw, gt = gk[behind], gw[behind], gt[behind]
    return out


def _peel_modl_ordered(
    gord: np.ndarray, gk: np.ndarray, gw: np.ndarray, gt: np.ndarray, size: int, layers: int
) -> list:
    """Emit archive MODL extra=0x7 submodels in ascending order 0..T-1 (reversed for shade()).
    Within each submodel, keep every overlapping front-facing fragment in ascending triangle
    draw order (matching GPU z-write disabled rendering)."""
    ordered = gord >= 0
    draw_seq: list[tuple[np.ndarray, np.ndarray]] = []
    for o in np.unique(gord[ordered]).tolist():
        sel = gord == o
        sk, st = gk[sel], gt[sel]
        if not len(sk):
            continue
        order = np.lexsort((st, sk))
        sk_s, st_s = sk[order], st[order]
        starts = np.flatnonzero(np.concatenate(([True], sk_s[1:] != sk_s[:-1])))
        runs = np.diff(np.append(starts, np.intp(len(sk_s))))
        occ = np.arange(len(sk_s)) - np.repeat(starts, runs)
        for rank in range(int(occ.max()) + 1):
            m = occ == rank
            draw_seq.append((sk_s[m], st_s[m]))
    if (~ordered).any():
        draw_seq.extend(reversed(_peel_simple(gk[~ordered], gw[~ordered], gt[~ordered], size, layers)))
    draw_seq.reverse()
    return draw_seq


def _peel_transparent(
    scene: Scene,
    gk: np.ndarray,
    gw: np.ndarray,
    gt: np.ndarray,
    depth: np.ndarray,
    size: int,
    layers: int,
    *,
    has_optics: bool,
) -> list:
    """Resolve see-through layers in front of opaque depth.

    When ``scene.trans_order`` records archive MODL ``extra = 0x7`` submodel indices
    (Driver.exe 0x006C2663 ``i & 0xF`` sort key), transparent submodels are emitted in
    exact archive submodel order ``0..T-1`` (reversed into ``frame.layers`` because
    ``shade()`` composites ``reversed(frame.layers)``), matching GPU draw order without
    depth-reordering or a 5-layer cap. Synthetic/Forza scenes without ``trans_order``
    fall back to depth peeling (with rank tie-breaking for coplanar optics twins)."""
    if not len(gk):
        return []
    front = gw > depth[gk]
    gk, gw, gt = gk[front], gw[front], gt[front]
    if not len(gk):
        return []
    if scene.trans_order is not None and has_optics:
        gord = scene.trans_order[gt]
        if (gord >= 0).any():
            return _peel_modl_ordered(gord, gk, gw, gt, size, layers)
    if not has_optics:
        return _peel_simple(gk, gw, gt, size, layers)
    mat_rank = np.array([_OPTICS_RANK.get(m.kind, 4) for m in scene.materials], np.int32)
    out = []
    for _ in range(max(layers, 5)):
        if not len(gk):
            break
        grank = mat_rank[scene.mat[gt]]
        gw_key = gw * (1.0 + grank.astype(np.float32) * 1e-6)
        _, gtri = _nearest(gk, gw_key, gt, size)
        on = np.flatnonzero(gtri >= 0)
        if not len(on):
            break
        out.append((on, gtri[on]))
        win_rank = np.full(size, -1, np.int32)
        win_rank[on] = mat_rank[scene.mat[gtri[on]]]
        win_w = np.full(size, -np.inf, np.float32)
        is_win = gtri[gk] == gt
        np.maximum.at(win_w, gk[is_win], gw[is_win])
        ww = win_w[gk]
        behind = (gw < ww * (1 - 1e-4)) | ((gw <= ww * (1 + 1e-4)) & (grank < win_rank[gk]))
        gk, gw, gt = gk[behind], gw[behind], gt[behind]
    return out


def _base_u8(mat: Material, raw: np.ndarray, colour: np.ndarray, n: int) -> np.ndarray:
    """Bit-exact fast path of `_base` for raw uint8 texels via `_U8_SRGB_LIN` / `_U8_F32`."""
    if mat.kind in PAINT_KINDS:
        return _U8_SRGB_LIN[raw[:, 0:1]] * (1 + (colour - 1) * _U8_F32[raw[:, 2:3]])
    if mat.packed:
        return np.repeat(_U8_SRGB_LIN[raw[:, 0:1]], 3, axis=1)
    if mat.kind not in ("chrome",):
        return _U8_SRGB_LIN[raw[:, :3]]
    return np.broadcast_to(mat.colour, (n, 3))


def _base(mat: Material, t: np.ndarray | None, colour: np.ndarray, n: int) -> np.ndarray:
    """Linear base colour of n points of a material (t: their texels, or None)."""
    if mat.kind in PAINT_KINDS:
        if t is not None:
            return _srgb_to_linear(t[:, 0:1]) * (1 + (colour - 1) * t[:, 2:3])
        return colour
    if mat.packed and t is not None:
        return np.repeat(_srgb_to_linear(t[:, 0:1]), 3, axis=1)
    if t is not None and mat.kind not in ("chrome",):
        return _srgb_to_linear(t[:, :3])
    return np.broadcast_to(mat.colour, (n, 3))


def _sky_occlusion(ao: np.ndarray, ny: np.ndarray) -> np.ndarray:
    """Undo the open-hemisphere sky factor (1 + n_y) / 2 from baked s0.w (#597)."""
    # TODO(fit, #550): physical=True / render_compare only (garage pictures use GPCH 26's
    # direct ao and 1 + 0.66 * (ao - 1) via GARAGE_STUDIO.ao_direct).
    hem = (1.0 + np.asarray(ny, dtype=np.float64)) * 0.5
    ao64 = np.asarray(ao, dtype=np.float64)
    occ = np.full(np.broadcast(ao64, hem).shape, 0.15, dtype=np.float64)
    np.divide(ao64, hem, out=occ, where=hem > 0.0)
    return np.clip(occ, 0.15, 1.0).astype(np.float32, copy=False)


def _studio_base(mat: Material, uv_sel: np.ndarray, cos_v: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray | None]:
    """(base_linear (n, 3), chrome_mask (n,) or None) for `_shade_studio`."""
    if mat.kind in PAINT_KINDS:
        colour = mat.paint.at(cos_v) if mat.paint is not None else np.broadcast_to(mat.colour, (n, 3))
    else:
        colour = mat.colour
    if mat.texture is None:
        return _base(mat, None, colour, n), None
    raw = _sample_raw(mat.texture, uv_sel)
    if mat.decal:
        sample = _U8_F32[raw] if raw.dtype == np.uint8 else raw
        return _decal_base(mat, sample, mat.paint.at(cos_v), cos_v), None
    chrome_mask = None
    if mat.kind == "chrome" and mat.packed:
        chrome_mask = _U8_F32[raw[:, 1]] if raw.dtype == np.uint8 else raw[:, 1]
    base = _base_u8(mat, raw, colour, n) if raw.dtype == np.uint8 else _base(mat, raw, colour, n)
    return base, chrome_mask


def _shade_studio(
    mat: Material,
    light: np.ndarray,
    nn: np.ndarray,
    uv_sel: np.ndarray,
    occ_1d: np.ndarray,
    rr: np.ndarray,
    lighting: Lighting,
    ao_1d: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    sh = SHADING[("metallic" if mat.paint.metallic else "paint") if mat.decal else mat.kind]
    if not mat.decal and (mat.texture is None or mat.texture.dtype == np.uint8):
        from dsfforza import _accel

        if mat.kind in PAINT_KINDS:
            mat_mode = 1
        elif mat.kind == "chrome":
            mat_mode = 4 if (mat.packed and mat.texture is not None) else 3
        elif mat.packed and mat.texture is not None:
            mat_mode = 2
        else:
            mat_mode = 0
        fast = _accel.car_render_shade_studio(
            nn,
            uv_sel,
            occ_1d,
            rr,
            ao_1d,
            light,
            sh,
            lighting,
            mat_mode,
            mat.colour,
            mat.paint if mat.kind in PAINT_KINDS else None,
            mat.texture,
            _U8_SRGB_LIN,
            _U8_F32,
        )
        if fast is not None:
            return fast
    dot_rn = (rr[:, 0] * nn[:, 0] + rr[:, 1] * nn[:, 1]) + rr[:, 2] * nn[:, 2]
    cos_v = np.clip(-dot_rn, 0, 1)
    base, chrome_mask = _studio_base(mat, uv_sel, cos_v, len(nn))
    f = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** 5
    refl = rr - (2 * dot_rn)[:, None] * nn
    blur = refl if sh.gloss == 1.0 else refl * sh.gloss + nn * (1 - sh.gloss)
    blur = blur / np.maximum(np.sqrt((blur[:, 0:1] ** 2 + blur[:, 1:2] ** 2) + blur[:, 2:3] ** 2), 1e-9)
    env = _environment(blur) * lighting.env if lighting.env != 1.0 else _environment(blur)
    if lighting.ao_direct and ao_1d is not None:
        occ = np.clip(ao_1d, 0.0, 1.0)[:, None]
        occ_dir = np.clip(1.0 + DIRECTIONAL_OCCLUSION * (occ - 1.0), 0.0, 1.0)
        spec_occ_term = occ_dir
    else:
        occ = occ_1d[:, None]
        occ_dir = np.clip(occ * 1.6, 0, 1)
        spec_occ_term = occ
    gnd = GROUND_AMBIENT * lighting.ground * lighting.ambient
    sky = SKY_AMBIENT * lighting.ambient
    ambient = (gnd + (sky - gnd) * (1 + nn[:, 1:2]) / 2) * occ
    lambert = np.clip(nn @ light, 0, None)[:, None] * (KEY_POWER * lighting.key)
    half = light[None] - rr
    half /= np.sqrt((half[:, 0:1] ** 2 + half[:, 1:2] ** 2) + half[:, 2:3] ** 2)
    ndh = (nn[:, 0] * half[:, 0] + nn[:, 1] * half[:, 1]) + nn[:, 2] * half[:, 2]
    spec_scale = lighting.key if lighting.spec is None else lighting.spec
    spec = sh.highlight * np.clip(ndh, 0, None) ** sh.power * spec_scale
    diffuse = base * (ambient + lambert * occ_dir)
    if chrome_mask is not None:
        # GPCH 20/66: diffuse uses tex.r, specular and reflection mask by tex.g.
        return diffuse + env * chrome_mask[:, None] * occ_dir + (spec * chrome_mask)[:, None] * spec_occ_term, f
    if sh.diffuse != 1.0:
        diffuse *= sh.diffuse
    r = (f * sh.reflect)[:, None]
    spec_occ = spec[:, None] * spec_occ_term
    if mat.kind == "chrome":
        return diffuse + env * base * r * occ + spec_occ, f
    return diffuse * (1 - r) + env * r * occ_dir + spec_occ, f


def _shade_material_slice(
    mat: Material,
    view: _View,
    light,
    nn,
    uv_m,
    occ_m,
    ray_m,
    ao_m,
    lighting: Lighting,
    lamp_m,
    lamp_rgb,
    forza_state,
    fib_m,
) -> tuple[np.ndarray, np.ndarray | None]:
    if mat.trim is not None:
        return _shade_trim(
            mat,
            view,
            light,
            nn,
            uv_m,
            occ_m,
            ray_m,
            lighting,
            fib_m if (fib_m is not None and mat.weave is not None) else None,
        )
    if mat.forza_lamp is not None:
        from dsfforza.harness import forza_render as fr

        return fr.shade_forza_opaque(mat, light, nn, uv_m, ray_m, lighting, forza_state, lamp_m, lamp_rgb), None
    if mat.kind == "optics_backing":
        return _shade_optics_backing(mat, light, nn, uv_m, ray_m, occ_m, lighting, lamp_m, lamp_rgb), None
    if mat.shading is not None:
        rgb, f = _shade_physical(mat, view, light, nn, uv_m, occ_m, ray_m, lighting)
        if mat.emissive and lamp_rgb is not None and lamp_m is not None and mat.texture is not None:
            on = lamp_m >= 0
            if on.any():
                rgb[on] += _sample(mat.texture, uv_m[on])[:, 3:4] * lamp_rgb[lamp_m[on]]
        return rgb, f
    return _shade_studio(mat, light, nn, uv_m, occ_m, ray_m, lighting, ao_m)


def _shade(
    scene: Scene,
    view: _View,
    light,
    n,
    uv,
    ao,
    ray,
    mats,
    lighting: Lighting = DAY,
    lamp=None,
    lamp_rgb=None,
    *,
    forza_state=None,
    fibres=None,
) -> tuple[np.ndarray, np.ndarray]:
    """Linear colour of opaque surface points, and their Fresnel term. lamp (N,): each
    point's lamp index (-1 none) into lamp_rgb (L, 3) for the emissive materials."""
    out = np.zeros((len(n), 3), np.float32)
    fres = np.zeros(len(n), np.float32)
    if not len(mats):
        return out, fres
    counts = np.bincount(mats, minlength=len(scene.materials))
    present = np.flatnonzero(counts)
    need_occ = (not lighting.ao_direct) or any(
        scene.materials[m].trim is not None
        or scene.materials[m].kind == "optics_backing"
        or scene.materials[m].shading is not None
        for m in present
    )
    occlusion = _sky_occlusion(ao, n[:, 1]) if need_occ else np.empty(len(n), np.float32)
    if len(present) > 2:
        order = np.argsort(mats, kind="mergesort")
        n_s, uv_s, ao_s, ray_s = n[order], uv[order], ao[order], ray[order]
        occ_s = occlusion[order] if need_occ else occlusion
        lamp_s = lamp[order] if lamp is not None else None
        fib_s = fibres[order] if fibres is not None else None
        out_s = np.zeros((len(n), 3), np.float32)
        fres_s = np.zeros(len(n), np.float32)
        pos = 0
        for m in present:
            end = pos + int(counts[m])
            rgb, f = _shade_material_slice(
                scene.materials[m],
                view,
                light,
                n_s[pos:end],
                uv_s[pos:end],
                occ_s[pos:end],
                ray_s[pos:end],
                ao_s[pos:end],
                lighting,
                lamp_s[pos:end] if lamp_s is not None else None,
                lamp_rgb,
                forza_state,
                fib_s[pos:end] if fib_s is not None else None,
            )
            out_s[pos:end] = rgb
            if f is not None:
                fres_s[pos:end] = f
            pos = end
        out[order] = out_s
        fres[order] = fres_s
        return out, fres
    for m in present:
        sel = np.flatnonzero(mats == m)
        rgb, f = _shade_material_slice(
            scene.materials[m],
            view,
            light,
            n[sel],
            uv[sel],
            occlusion[sel],
            ray[sel],
            ao[sel],
            lighting,
            lamp[sel] if lamp is not None else None,
            lamp_rgb,
            forza_state,
            fibres[sel] if fibres is not None else None,
        )
        out[sel] = rgb
        if f is not None:
            fres[sel] = f
    return out, fres


def _channel(t: np.ndarray | None, mask: str | None, n: int) -> np.ndarray:
    if mask is None or t is None:
        return np.ones(n, np.float32)
    ch = t[:, {"r": 0, "g": 1, "b": 2, "a": 3}[mask]]
    # D3D9 sRGB-decodes RGB channels on DSF vehicle textures (dwCaps 0x409008 & 0x8000,
    # Driver.exe 0xbc017e -> 0xbc3b2c), while alpha stays linear.
    return ch if mask == "a" else _srgb_to_linear(ch)


SUN_ELEVATION = 25.0  # degrees: compare renders' sun, beyond the car as the camera sees it
SUN_POWER = 1.0  # its specular against the key light's (no diffuse: the tone stays the garage's)


def _sun(view: _View) -> np.ndarray:
    """Towards the sun: from beyond the car, SUN_ELEVATION above the horizon."""
    away = -view.eye_dir * np.array([1.0, 0.0, 1.0])
    away /= max(np.linalg.norm(away), 1e-9)
    e = math.radians(SUN_ELEVATION)
    return away * math.cos(e) + np.array([0.0, math.sin(e), 0.0])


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


def _shade_optics_mul(mat: Material, uv: np.ndarray) -> np.ndarray:
    """FORZA_LensMultiply (DESTCOLOR, ZERO): max(srgb_to_linear(tex.rgb) * scale + bias, 0)."""
    opt = mat.optics or Optics("mul")
    lin = (
        _srgb_to_linear(_sample(mat.texture, uv)[:, :3])
        if mat.texture is not None
        else np.ones((len(uv), 3), np.float32)
    )
    scale = np.asarray(opt.scale, np.float32)
    bias = np.asarray(opt.bias, np.float32)
    return np.maximum(lin * scale + bias, 0.0).astype(np.float32)


def _shade_optics_refl(
    mat: Material, n: np.ndarray, ray: np.ndarray, occlusion: np.ndarray, lighting: Lighting
) -> np.ndarray:
    """FORZA_LensReflect (ONE, ONE): Forza detail_glass_* pass 1 Fresnel clearcoat.
    Forza writes E^2 * k into its sqrt(linear) RT without sqrt(), so linear energy (at B=0)
    is (E^2 * k)^2 with LDR-clamped envmap and reflectionScaler = 1.0."""
    opt = mat.optics or Optics("refl")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    p = np.where(
        cos_v > 0.0, np.power(np.maximum(cos_v, 0.0), opt.fresnel_power), 1.0 if opt.fresnel_power == 0.0 else 0.0
    )
    f = opt.fresnel_scale * p + opt.fresnel_bias_a
    k = np.maximum(opt.glancing + (opt.direct - opt.glancing) * f, 0.0)
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    lit = np.clip(occlusion * 1.6, 0.0, 1.0)[:, None]
    env_ldr = np.clip(_environment(refl) * lighting.env, 0.0, 1.0)
    refl_term = env_ldr * k[:, None]
    return np.maximum((refl_term * refl_term) * lit, 0.0).astype(np.float32)


def _eval_backing_rgb(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate decoded Forza unlit + live DSF-driven glow for `FORZA_LampBacking` / `FORZA_LampGlass`.
    Returns `(col_hdr (N, 3), tex_a (N,), fr_raw (N,))`."""
    opt = mat.optics or Optics("backing")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    fres = opt.f0 + (1.0 - opt.f0) * (1.0 - cos_v) ** 5
    fr_raw = opt.fresnel_scalar * fres
    fr = np.clip(fr_raw, 0.0, 1.0)
    if mat.texture is not None:
        t = _sample(mat.texture, uv)
        tex_lin = _srgb_to_linear(t[:, :3])
        tex_a = t[:, 3]
    else:
        tex_lin = np.ones((len(n), 3), np.float32)
        tex_a = np.ones(len(n), np.float32)
    occ = occlusion[:, None]
    lit = np.clip(occ * 1.6, 0.0, 1.0)
    amb = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1.0 + n[:, 1:2]) / 2.0) * occ * lighting.ambient
    hl = np.clip(0.5 * (n @ light) + 0.5, 0.0, 1.0) ** 2
    dir_light = hl[:, None] * KEY_POWER * lighting.key * lit
    refl = ray - 2.0 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    env_lit = np.clip(_environment(refl) * lighting.env, 0.0, 1.0) * (1.0 + (lit - 1.0) * opt.env_dampner)

    gc = np.asarray(opt.glass_color[:3], np.float32)[None, :]
    amb_c = np.asarray(opt.ambient_color, np.float32)[None, :]
    brake_tint = np.ones((len(n), 3), np.float32)
    emission = np.zeros((len(n), 3), np.float32)
    if opt.inv_slot_scale > 0.0 and lamp is not None and lamp_rgb is not None:
        on = lamp >= 0
        if on.any():
            lc = np.maximum(lamp_rgb[lamp[on]], 0.0)
            lvl = np.clip(lc.max(axis=1) * opt.inv_slot_scale, 0.0, 1.0)
            glow_c = np.asarray(opt.glow_color, np.float32)[None, :]
            if opt.mask_mode >= 3:
                thresh = opt.run_lvl + 0.005 if opt.run_lvl > 0.0 else 0.005
                brake_on = lvl > thresh
                if brake_on.any():
                    idx_on = np.flatnonzero(on)[brake_on]
                    brake_tint[idx_on] = glow_c
            else:
                if opt.run_lvl > 0.0:
                    run_c = np.asarray(opt.glow_run_color, np.float32)[None, :]
                    run_t = np.clip(lvl / opt.run_lvl, 0.0, 1.0)[:, None]
                    brk_t = np.clip((lvl - opt.run_lvl) / max(1.0 - opt.run_lvl, 1e-4), 0.0, 1.0)[:, None]
                    g_col = (run_c + (glow_c - run_c) * brk_t) * run_t
                else:
                    g_col = glow_c * lvl[:, None]
                if opt.mask_mode >= 2:
                    emission[on] = g_col
                elif opt.mask_mode == 1:
                    emission[on] = tex_lin[on] * g_col
                else:
                    emission[on] = tex_a[on, None] * g_col

    dir_term = gc * opt.paint_scale * dir_light
    if opt.is_lamp_glass:
        unlit = tex_lin * (gc * amb_c * amb + dir_term + (env_lit - dir_term) * fr[:, None])
    elif opt.is_fm4:
        unlit = amb_c * amb + tex_lin * (dir_term * brake_tint + opt.cube_scale * env_lit)
    else:
        unlit = tex_lin * (gc * brake_tint * (opt.paint_scale * dir_light + amb_c * amb) + opt.cube_scale * env_lit)
    return np.clip(unlit + emission, 0.0, 1024.0).astype(np.float32), tex_a, fr_raw


def _shade_optics_backing(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> np.ndarray:
    """FORZA_LampBacking (opaque): decoded Forza lamp/reflector/opaque-lights_gls_* in linear HDR."""
    col, _, _ = _eval_backing_rgb(mat, light, n, uv, ray, occlusion, lighting, lamp, lamp_rgb)
    return col


def _shade_optics_glass(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """FORZA_LampGlass (ONE, INVSRCALPHA premul): translucent lights_gls_* / reflector."""
    opt = mat.optics or Optics("lamp_glass")
    col, tex_a, fr_raw = _eval_backing_rgb(mat, light, n, uv, ray, occlusion, lighting, lamp, lamp_rgb)
    if opt.is_lamp_glass:
        a = np.full(len(n), opt.max_opacity, np.float32)
    else:
        a = np.minimum(np.maximum(np.maximum(tex_a, opt.glass_color[3]) + fr_raw, 0.0), opt.max_opacity).astype(
            np.float32
        )
    a_lin = np.clip(a * (2.0 - a), 0.0, 1.0).astype(np.float32)
    add = np.clip((a * a)[:, None] * col, 0.0, 1024.0).astype(np.float32)
    through = np.repeat((1.0 - a_lin)[:, None], 3, axis=1)
    return add, through


def _fetch_cover_slot_lvl(slot_f: float, inv_scale: float, lamp_rgb: np.ndarray, lamp_by_byte: dict | None) -> float:
    b = int(round(slot_f))
    if b <= 0 or inv_scale <= 0.0:
        return 0.0
    if lamp_by_byte is not None:
        idx = lamp_by_byte.get(b)
    else:
        idx = b - 1 if 0 < b <= len(lamp_rgb) else None
    if idx is None or not (0 <= idx < len(lamp_rgb)):
        return 0.0
    lc = np.maximum(lamp_rgb[idx], 0.0)
    return float(min(1.0, max(0.0, float(lc.max()) * inv_scale)))


def _cover_emit_add(
    opt: Optics,
    emit_tex: np.ndarray,
    uv: np.ndarray,
    pos_local: np.ndarray | None,
    a: np.ndarray,
    cover_rgb: np.ndarray,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray,
    lamp_by_byte: dict | None = None,
) -> np.ndarray:
    """Extra premultiplied linear RGB from FORZA_LampCover g_texCoverEmitMap."""
    src_xy = pos_local[:, :2] if pos_local is not None else uv
    em_uv = np.column_stack(
        (src_xy[:, 0] * opt.emit_uv[0] + opt.emit_uv[2], src_xy[:, 1] * opt.emit_uv[1] + opt.emit_uv[3])
    )
    em = _sample_clamp(emit_tex, em_uv)
    one_minus_a = 1.0 - a
    if opt.cover_v4:
        lvl_l = np.array(
            [
                _fetch_cover_slot_lvl(opt.cover_slot_l[c], opt.cover_inv_scale[c], lamp_rgb, lamp_by_byte)
                for c in range(4)
            ],
            dtype=np.float32,
        )
        lvl_r = np.array(
            [
                _fetch_cover_slot_lvl(opt.cover_slot_r[c], opt.cover_inv_scale[c], lamp_rgb, lamp_by_byte)
                for c in range(4)
            ],
            dtype=np.float32,
        )
        is_left = (pos_local[:, 0] >= 0.0)[:, None] if pos_local is not None else np.ones((len(a), 1), bool)
        lvl = np.where(is_left, lvl_l[None, :], lvl_r[None, :])
        c0 = np.asarray(opt.cover_col0, np.float32)[None, :]
        if opt.cover_run_lvl0 > 0.0:
            c0r = np.asarray(opt.cover_col0_run, np.float32)[None, :]
            run_t = np.clip(lvl[:, 0] / opt.cover_run_lvl0, 0.0, 1.0)[:, None]
            brk_t = np.clip((lvl[:, 0] - opt.cover_run_lvl0) / max(1.0 - opt.cover_run_lvl0, 1e-4), 0.0, 1.0)[:, None]
            col0 = (c0r + (c0 - c0r) * brk_t) * run_t
        else:
            col0 = c0 * lvl[:, 0:1]
        col1 = np.asarray(opt.cover_col1, np.float32)[None, :] * lvl[:, 1:2]
        col2 = np.asarray(opt.cover_col2, np.float32)[None, :] * lvl[:, 2:3]
        col3 = np.asarray(opt.cover_col3, np.float32)[None, :] * lvl[:, 3:4]
        em_sq = em * em
        b_emit = em_sq[:, 3:4] * col0 + em_sq[:, 0:1] * col1 + em_sq[:, 1:2] * col2 + em_sq[:, 2:3] * col3
        return (2.0 * a * one_minus_a)[:, None] * np.sqrt(np.maximum(cover_rgb, 0.0) * np.maximum(b_emit, 0.0))
    # Legacy v3 path
    em_rear = (pos_local[:, 2] <= opt.emit_mid_z).astype(np.float32) if pos_local is not None else 1.0
    m_emit = (em[:, 0] * em[:, 0]) * opt.emit_max * em_rear
    m_dsf = em[:, 3] * em_rear
    lc = np.zeros((len(a), 3), np.float32)
    if lamp is not None:
        lit_l = lamp >= 0
        if lit_l.any():
            lc[lit_l] = np.maximum(lamp_rgb[lamp[lit_l]], 0.0)
    b_forza = m_emit[:, None] * lc
    b_excess = np.maximum(m_emit - m_dsf, 0.0)[:, None] * lc
    return ((one_minus_a * one_minus_a)[:, None] * b_excess) + (
        (2.0 * a * one_minus_a)[:, None] * np.sqrt(np.maximum(cover_rgb, 0.0) * b_forza)
    )


def _shade_optics_cover(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None = None,
    lamp_rgb: np.ndarray | None = None,
    pos_local: np.ndarray | None = None,
    lamp_by_byte: dict | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """FORZA_LampCover (ONE, INVSRCALPHA premul): decoded Forza glass / lights_glass shader.
    Outputs premultiplied a^2 * cover_rgb + Forza sqrt-RT cross-term and transmittance (1 - a)^2."""
    opt = mat.optics or Optics("cover")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    fres = opt.f0 + (1.0 - opt.f0) * (1.0 - cos_v) ** 5
    fr_raw = opt.fresnel_scalar * fres
    fr = np.clip(fr_raw, 0.0, 1.0)
    if opt.is_textured and mat.texture is not None:
        t = _sample(mat.texture, uv)
        tex_lin = _srgb_to_linear(t[:, :3])
        albedo = tex_lin * opt.paint_scale
        tex_a = t[:, 3]
    else:
        tex_lin = np.ones((len(n), 3), np.float32)
        albedo = tex_lin
        tex_a = np.zeros(len(n), np.float32)
    gc_rgb = np.asarray(opt.glass_color[:3], np.float32)
    gc_w = opt.glass_color[3]
    spec_rgb = np.asarray(opt.spec_color, np.float32)
    occ = occlusion[:, None]
    lit = np.clip(occ * 1.6, 0.0, 1.0)
    hl = np.clip(0.5 * (n @ light) + 0.5, 0.0, 1.0) ** 2
    dir_light = hl[:, None] * KEY_POWER * lighting.key * lit
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    rdl = np.clip(refl @ light, 0.0, 1.0)
    sp_pow = np.where(rdl > 0.0, np.power(rdl, opt.spec_power), 1.0 if opt.spec_power == 0.0 else 0.0)
    sp = sp_pow * opt.spec_intensity * lighting.key * occ[:, 0]
    env_lit = np.clip(_environment(refl) * lighting.env, 0.0, 1.0) * (1.0 + (lit - 1.0) * opt.env_dampner)
    if opt.is_textured:
        lit_base = albedo * gc_rgb * dir_light
        env_term = env_lit * tex_lin
        a = np.minimum(np.maximum(np.maximum(tex_a, gc_w) + sp + fr_raw, 0.0), opt.max_opacity)
    else:
        lit_base = gc_rgb * (0.4 + 0.6 * hl)[:, None] + (sp[:, None] * spec_rgb)
        env_term = env_lit
        a = np.minimum(np.maximum(gc_w + sp + fr_raw, 0.0), opt.max_opacity)
    cover_rgb = lit_base * (1.0 - fr[:, None]) + env_term * fr[:, None]
    a_lin = np.clip(a * (2.0 - a), 0.0, 1.0).astype(np.float32)
    add = np.maximum((a * a)[:, None] * cover_rgb, 0.0)
    if (
        opt.emit_max > 0.0
        and mat.emit_texture is not None
        and lamp_rgb is not None
        and (opt.cover_v4 or lamp is not None)
    ):
        add = add + _cover_emit_add(
            opt, mat.emit_texture, uv, pos_local, a, cover_rgb, lamp, lamp_rgb, lamp_by_byte=lamp_by_byte
        )
    through = np.repeat((1.0 - a_lin)[:, None], 3, axis=1)
    return np.clip(add, 0.0, 1024.0).astype(np.float32), through.astype(np.float32)


def _shadow(view: _View, k: np.ndarray) -> np.ndarray:
    """Soft contact shadow alpha where the view ray meets the floor under the car."""
    from dsfforza import _accel

    half = (view.hi - view.lo) / 2
    cx, cz = float(view.centre[0]), float(view.centre[2])
    soft = 0.28  # m; TODO(fit, #550): the footprint (0.92, 0.95) and softness are chosen
    fast = _accel.car_render_shadow(
        k,
        view.eye,
        view.fwd,
        view.right,
        view.up,
        view.width,
        view.height,
        view.focal,
        view.ground,
        cx,
        cz,
        float(half[0] * 0.92),
        float(half[2] * 0.95),
        soft,
        COMPARE_SHADOW_ALPHA,
    )
    if fast is not None:
        return fast
    ray = view.rays(k)
    t = (view.ground - view.eye[1]) / np.minimum(ray[:, 1], -1e-6)
    hit = view.eye[None] + ray * t[:, None]
    dx = np.abs(hit[:, 0] - cx) - half[0] * 0.92
    dz = np.abs(hit[:, 2] - cz) - half[2] * 0.95
    outside = np.hypot(np.clip(dx, 0, None), np.clip(dz, 0, None)) + np.minimum(np.maximum(dx, dz), 0)
    a = np.clip(0.5 - outside / soft, 0, 1)
    a = a * a * (3 - 2 * a)
    return np.where(t > 0, a * COMPARE_SHADOW_ALPHA, 0.0)


def coverage(scene: Scene, camera: Camera, width: int, height: int) -> np.ndarray:
    """(height, width) bool: pixels the car covers (for the camera fit)."""
    from dsfforza import _accel

    view = _View(scene, camera, width, height)
    fast = _accel.car_render_coverage(
        scene._pos_f32(), view.eye, view.fwd, view.right, view.up, width, height, view.focal
    )
    if fast is not None:
        return fast
    sx, sy, sz = view.project(scene.pos)
    keep = np.flatnonzero(sz.min(axis=1) > 1e-3)
    k, _, _ = _fragments(sx[keep], sy[keep], 1 / sz[keep], width, height)
    mask = np.zeros(width * height, bool)
    mask[k] = True
    return mask.reshape(height, width)


FIT_GRID = (range(24, 53, 4), range(0, 29, 4), (0.9, 1.1, 1.3, 1.6, 2.0, 2.6, 3.5, 5.0))


def fit_camera(scene: Scene, score, size: tuple[int, int] = (360, 240)) -> tuple[float, Camera]:
    """The camera whose coverage mask scores best: a coarse grid over yaw, pitch
    and distance (FIT_GRID), then 1-degree / 10% steps around the best."""
    best = (-math.inf, VANILLA_CAMERA)
    for yaw in FIT_GRID[0]:
        for pitch in FIT_GRID[1]:
            for dist in FIT_GRID[2]:
                cam = Camera(float(yaw), float(pitch), dist)
                best = max(best, (score(coverage(scene, cam, *size)), cam), key=lambda b: b[0])
    c = best[1]
    for yaw in np.arange(c.yaw - 3, c.yaw + 3.5, 1.0):
        for pitch in np.arange(max(0.0, c.pitch - 3), c.pitch + 3.5, 1.0):
            for f in (0.82, 0.9, 1.0, 1.1, 1.22):
                cam = Camera(float(yaw), float(pitch), round(c.distance * f, 3))
                best = max(best, (score(coverage(scene, cam, *size)), cam), key=lambda b: b[0])
    return best


def shade(
    scene: Scene,
    frame: Frame,
    lighting: Lighting = DAY,
    lamp_rgb: np.ndarray | None = None,
    shadow: bool = True,
    *,
    forza_state: object | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Linear colour (size, 3) and straight alpha (size,) of a rasterised frame.
    lamp_rgb (L, 3): each of scene.lamps' emission in this light (dsf_lamp_rgb).
    forza_state: optional ForzaLampState driving exact Forza decoded lamp shaders."""
    view = frame.view
    light = _light(view)
    sx, sy, sw = frame.sx, frame.sy, frame.sw
    size = view.width * view.height
    tri = frame.tri
    colour = np.zeros((size, 3), np.float32)
    alpha = np.zeros(size, np.float32)
    hit = np.flatnonzero(tri >= 0)
    if len(hit):
        n, uv, ao, ray = _surface(scene, view, sx, sy, sw, hit, tri[hit])
        lamp = scene.lamp[tri[hit]] if scene.lamp is not None else None
        fibres = None
        if scene.fibre is not None:
            fibres = np.zeros_like(n)
            on = np.flatnonzero(np.array([m.weave is not None for m in scene.materials])[scene.mat[tri[hit]]])
            ids = tri[hit[on]]
            lam = _barycentrics(view, sx, sy, sw, hit[on], ids)
            fibres[on] = np.einsum("ni,nij->nj", lam, scene.fibre[ids])
        c, _ = _shade(
            scene,
            view,
            light,
            n,
            uv,
            ao,
            ray,
            scene.mat[tri[hit]],
            lighting,
            lamp,
            lamp_rgb,
            forza_state=forza_state,
            fibres=fibres,
        )
        colour[hit] = c
        alpha[hit] = 1
    # Floor shadow under everything else.
    if shadow:
        empty = np.flatnonzero(alpha == 0)
        if len(empty):
            alpha[empty] = _shadow(view, empty)
    # See-through layers, far first.
    for on, gtri in reversed(frame.layers):
        n, uv, ao, ray = _surface(scene, view, sx, sy, sw, on, gtri)
        mats = scene.mat[gtri]
        present = (
            np.flatnonzero(np.bincount(mats, minlength=len(scene.materials)))
            if len(mats)
            else np.empty(0, dtype=np.intp)
        )
        for m in present:
            sel = np.flatnonzero(mats == m)
            px = on[sel]
            mat = scene.materials[m]
            if mat.forza_lamp is not None:
                from dsfforza.harness import forza_render as fr

                lp = scene.lamp[gtri[sel]] if scene.lamp is not None else None
                colour[px], alpha[px] = fr.composite_forza_layer(
                    colour[px], alpha[px], mat, light, n[sel], uv[sel], ray[sel], lighting, forza_state, lp, lamp_rgb
                )
                continue
            if mat.kind == "optics_mul":
                # DESTCOLOR, ZERO: multiplies existing surface colour, leaves alpha unchanged.
                colour[px] = colour[px] * _shade_optics_mul(mat, uv[sel])
                continue
            if mat.kind == "optics_refl":
                # ONE, ONE: additive Fresnel clearcoat over the multiplied lens.
                add_r = _shade_optics_refl(mat, n[sel], ray[sel], _sky_occlusion(ao[sel], n[sel, 1]), lighting)
                a = alpha[px]
                new_a = np.clip(np.maximum(a, add_r.max(axis=1)), 0.0, 1.0)
                colour[px] = (colour[px] * a[:, None] + add_r) / np.maximum(new_a[:, None], 1e-6)
                alpha[px] = new_a
                continue
            add_c, through_c = _shade_transparent_mat(
                scene,
                view,
                sx,
                sy,
                sw,
                mat,
                light,
                n[sel],
                uv[sel],
                ao[sel],
                ray[sel],
                px,
                gtri[sel],
                lighting,
                lamp_rgb,
            )
            a = alpha[px]
            new_a = 1 - (1 - a) * through_c.mean(axis=1)
            colour[px] = (colour[px] * a[:, None] * through_c + add_c) / np.maximum(new_a[:, None], 1e-6)
            alpha[px] = new_a
    return colour, alpha


def _shade_transparent_mat(
    scene: Scene,
    view: _View,
    sx,
    sy,
    sw,
    mat: Material,
    light,
    n,
    uv,
    ao,
    ray,
    px,
    tri_sel,
    lighting: Lighting,
    lamp_rgb,
) -> tuple[np.ndarray, np.ndarray]:
    if mat.kind == "trim_alpha":
        occ = _sky_occlusion(ao, n[:, 1])
        rgb, _ = _shade_trim(mat, view, light, n, uv, occ, ray, lighting, None)
        a = _sample(mat.texture, uv)[:, 3:4] if mat.texture is not None else np.ones((len(n), 1), np.float32)
        return (rgb * a).astype(np.float32), np.repeat((1.0 - a).astype(np.float32), 3, axis=1)
    if mat.kind == "optics_glass":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        return _shade_optics_glass(mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
    if mat.kind == "optics_cover":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        pos_loc = None
        if mat.optics is not None and mat.optics.emit_max > 0.0 and mat.emit_texture is not None:
            lam_c = _barycentrics(view, sx, sy, sw, px, tri_sel)
            pt_c = scene.pos[tri_sel]
            pos_loc = (lam_c[:, 0:1] * pt_c[:, 0] + lam_c[:, 1:2] * pt_c[:, 1]) + lam_c[:, 2:3] * pt_c[:, 2]
        lamp_by_byte = scene.info.get("lamp_by_byte") if isinstance(scene.info, dict) else None
        return _shade_optics_cover(
            mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb, pos_loc, lamp_by_byte=lamp_by_byte
        )
    if mat.kind == "lens":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        return _shade_lens(mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
    return _shade_glass(mat, light, n, uv, ray, lighting)


def to_rgba(
    colour: np.ndarray,
    alpha: np.ndarray,
    width: int,
    height: int,
    lighting: Lighting = DAY,
    *,
    active: np.ndarray | None = None,
) -> np.ndarray:
    """(height, width, 4) uint8 straight-alpha RGBA of shade()'s linear colour."""
    if lighting.exposure is None:
        from dsfforza import _accel

        use_tg = lighting.tint != (1.0, 1.0, 1.0) or lighting.gamma != 1.0
        fast = _accel.car_render_to_rgba(
            colour,
            alpha,
            width,
            height,
            lighting.tint,
            lighting.gamma,
            EXPOSURE,
            use_tint_gamma=use_tg,
            active=active,
        )
        if fast is not None:
            return fast
    out = np.zeros((width * height, 4), np.uint8)
    if lighting.exposure is None:
        if active is not None:
            if len(active):
                ac = colour[active]
                nz_sub = (ac[:, 0] != 0) | (ac[:, 1] != 0) | (ac[:, 2] != 0)
                if nz_sub.any():
                    nz = active[nz_sub]
                    rgb = _linear_to_srgb(display(ac[nz_sub], lighting))
                    out[nz, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
                aa = alpha[active]
                an_sub = aa > 0
                if an_sub.any():
                    out[active[an_sub], 3] = np.clip(aa[an_sub] * 255 + 0.5, 0, 255).astype(np.uint8)
        else:
            nz = np.flatnonzero((colour[:, 0] != 0) | (colour[:, 1] != 0) | (colour[:, 2] != 0))
            if len(nz):
                rgb = _linear_to_srgb(display(colour[nz], lighting))
                out[nz, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
            an = np.flatnonzero(alpha > 0)
            if len(an):
                out[an, 3] = np.clip(alpha[an] * 255 + 0.5, 0, 255).astype(np.uint8)
    else:
        rgb = _linear_to_srgb(display(colour, lighting))
        out[:, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
        out[:, 3] = np.clip(alpha * 255 + 0.5, 0, 255).astype(np.uint8)
    return out.reshape(height, width, 4)


def _garage_shadow(rgba: np.ndarray, params: tuple[float, float, float, float, float]) -> None:
    """Place the studio drop shadow behind the straight-alpha car in place."""
    from PIL import Image, ImageFilter

    dx, dy, sigma, peak, height = map(float, params)
    alpha = rgba[..., 3]
    rows = np.flatnonzero((alpha > 250).any(axis=1))
    if not len(rows):
        return
    # The card compositor scales the solid box (alpha > 250), excluding the
    # shadow. Work in those same units before the crop and area filter.
    scale = int(rows[-1] + 1 - rows[0]) / height
    h_img, w_img = alpha.shape
    radius = sigma * scale
    ox, oy = round(dx * scale), round(dy * scale)
    # Crop GaussianBlur to the non-zero alpha bbox padded by >5*sigma so boundary pixels are exact.
    any_y = np.flatnonzero(alpha.any(axis=1))
    any_x = np.flatnonzero(alpha.any(axis=0))
    pad = max(16, math.ceil(radius * 5.0) + 4)
    sy0, sy1 = max(0, int(any_y[0]) - pad), min(h_img, int(any_y[-1]) + 1 + pad)
    sx0, sx1 = max(0, int(any_x[0]) - pad), min(w_img, int(any_x[-1]) + 1 + pad)
    blurred = np.asarray(Image.fromarray(alpha[sy0:sy1, sx0:sx1]).filter(ImageFilter.GaussianBlur(radius)))
    # Overlap between blurred pasted at (sx0 + ox, sy0 + oy) and [0..h_img, 0..w_img].
    dy0, dx0 = max(0, sy0 + oy), max(0, sx0 + ox)
    dy1, dx1 = min(h_img, sy1 + oy), min(w_img, sx1 + ox)
    if dy0 >= dy1 or dx0 >= dx1:
        return
    cov = blurred[dy0 - (sy0 + oy) : dy1 - (sy0 + oy), dx0 - (sx0 + ox) : dx1 - (sx0 + ox)]
    sub_alpha = alpha[dy0:dy1, dx0:dx1]
    ry, rx = np.nonzero((cov > 0) & (sub_alpha < 255))
    if not len(ry):
        return
    a = sub_alpha[ry, rx].astype(float)
    # Black behind the car changes alpha but preserves premultiplied RGB.
    combined = a + (1 - a / 255) * cov[ry, rx] * (peak / 255)
    sub_rgba = rgba[dy0:dy1, dx0:dx1]
    sub_rgba[ry, rx, :3] = np.rint(sub_rgba[ry, rx, :3] * (a / combined)[:, None])
    sub_alpha[ry, rx] = np.rint(combined)


def render(scene: Scene, camera: Camera = VANILLA_CAMERA, width: int = 900, height: int = 480) -> np.ndarray:
    """(height, width, 4) uint8 straight-alpha RGBA: the car, its glass and its
    floor shadow on a transparent background."""
    frame = rasterize(scene, _View(scene, camera, width, height))
    colour, alpha = shade(scene, frame, GARAGE_STUDIO, shadow=False)
    hit = np.flatnonzero(frame.tri >= 0)
    if frame.layers:
        active_mask = np.zeros(width * height, bool)
        active_mask[hit] = True
        for on, _ in frame.layers:
            active_mask[on] = True
        active = np.flatnonzero(active_mask)
    else:
        active = hit
    rgba = to_rgba(colour, alpha, width, height, GARAGE_STUDIO, active=active)
    _garage_shadow(rgba, GARAGE_SHADOW)
    return rgba
