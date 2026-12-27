"""Read stock FH4 car scenes, shared materials, meshes and animation clips."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import math
import os
import struct
import zipfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from uuid import UUID

import numpy as np
from PIL import Image

from dsfforza import REPO
from dsfforza.convert import (
    active_aero,
    fh4_aero,
    fh4_backing,
    fh4_calipers,
    fh4_doors,
    fh4_emblems,
    fh4_forzavista,
    fh4_gauges,
    fh4_glass,
    fh4_lamps,
    fh4_needles,
    fh4_paint,
    paint,
)
from dsfforza.convert import (
    forza_materials as fm,
)
from dsfforza.convert.cockpit import geometry as instruments
from dsfforza.convert.fh4_dials import DialSection, GaugeCover, PrivateGauge
from dsfforza.convert.forza2dsf.car import CarDims, ForzaCar, PlateLocator, SceneInputs, tyre_centre, tyre_size
from dsfforza.formats import carbin, fh4_gsf, panel_animation
from dsfforza.formats import forza_gr2 as gr

# ForzaTech-extraction-tools d126767b, scripts/carbin_importer.py, normalized LF.
READER = "edb0636ece7ff59473c637618100561837224c424941d395030145ebefaeec84"


def reader():
    """Use the pinned local Blender importer's data classes without running its scene/UI code."""
    path = REPO / "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"
    if not path.is_file():
        raise FileNotFoundError(f"Install ForzaTech-extraction-tools d126767b under _ref, missing {path}")
    source = path.read_text(encoding="utf-8")
    if hashlib.sha256(source.encode()).hexdigest() != READER:
        raise ValueError(f"Need ForzaTech-extraction-tools d126767b at {path}")
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    # Reference importer settings for Horizon, all seven LOD bits, no Blender materials.
    ns = {
        "io": io,
        "os": os,
        "math": math,
        "struct": struct,
        "UUID": UUID,
        "defaultdict": defaultdict,
        "series": 2,
        "series_is_weak": False,
        "use_materials": False,
        "shader_processor": 0,
        "requested_level_of_detail": 127,
    }
    exec(compile(tree, str(path), "exec"), ns)
    # The importer keeps views into parent BytesIO streams. Keep the backing bytes alive instead.
    ns["BinaryStream"].__getitem__ = lambda self, key: memoryview(self._stream.getvalue())[key]
    fh4_lamps.bind(ns)
    fh4_emblems.bind(ns)
    fh4_forzavista.bind(ns)
    fh4_paint.bind(ns)
    fh4_calipers.bind(ns)
    return ns


def stock(scene):
    # CarScene also has fixed parts. Some cars keep the entire platform here.
    for part in scene.parts:
        if part is not scene.part_wheels and part is not scene.part_brakes:
            yield from part.models
    for part in scene.upgradable_parts:
        ids = {u.id for u in part.upgrades.values() if u.is_stock and u.parent_is_stock}
        for item in part.models:
            if ids.intersection(item.upgrade_ids):
                yield item.model
    yield from scene.part_wheels.models


class Library:
    """Resolve reference-reader GAME: paths only inside the supplied media ZIPs."""

    def __init__(self, stack, cars, archive, ns, media):
        self.ns = ns
        self.stack = stack
        self.cars = cars
        self.index = {}
        self.mount(archive, "cars/" + media)
        for root, directory in [(cars, "cars/_library"), (cars.parent, "_library")]:
            for name in ("Materials", "Textures", "Shaders"):
                for path in sorted((root / "_library").glob(name + "*.zip")):
                    self.mount(stack.enter_context(zipfile.ZipFile(path)), directory + "/" + name)
        # The PG library is split by category, e.g. the Megane R26.R
        # references materialspg/characters/ZeroBlack.materialbin.
        for category in ("materialspg", "shaderspg", "texturespg"):
            for path in (cars.parent / "_library" / category).glob("*.zip"):
                self.mount(stack.enter_context(zipfile.ZipFile(path)), f"_library/{category}/{path.stem}")
        ns["path_resolver"] = self
        ns["open"] = self.open
        ns["MaterialInstance"].deserialize = self.bind(ns)

    def mount(self, z, directory):
        for name in z.namelist():
            path = f"game:/media/{directory}/{name}".lower()
            self.index[path] = z, name

    def resolve(self, path):
        return path.replace("\\", "/").lower()

    def read(self, path):
        key = self.resolve(path)
        if key not in self.index and key.startswith("game:/media/cars/"):
            # Some materials are inherited from another car (Bone Shaker
            # references Twin Mill). Only mount a sibling archive by stem.
            media = key.split("/")[3]
            for sibling in self.cars.glob("*.zip"):
                if sibling.stem.casefold() == media and not sibling.is_symlink():
                    self.mount(self.stack.enter_context(zipfile.ZipFile(sibling)), "cars/" + media)
                    break
        if key not in self.index and key.endswith(".swatchbin"):
            return self.sibling_texture(key.rsplit("/", 1)[-1])
        archive, member = self.index[key]
        return archive.read(member)

    def sibling_texture(self, filename):
        # Some alternate library references retain the base car's filename
        # and GUID (650S Spider). Never substitute a different GUID.
        try:
            UUID(filename.removesuffix(".swatchbin").rsplit("_", 1)[-1])
        except ValueError as exc:
            raise KeyError(filename) from exc
        matches = []
        for path in self.cars.glob("*.zip"):
            if filename.startswith(path.stem.casefold() + "_") and not path.is_symlink():
                with zipfile.ZipFile(path) as archive:
                    matches.extend(
                        archive.read(n) for n in archive.namelist() if n.rsplit("/", 1)[-1].casefold() == filename
                    )
        if len(matches) != 1:
            raise KeyError(filename)
        return matches[0]

    def open(self, path, *_args):
        return io.BytesIO(self.read(path))

    @staticmethod
    def bind(ns):
        def load(instance, blob):
            instance.name = blob.metadata[ns["Tag"].Name].read_string()
            instance.params = ns["MaterialSystemObject"]()
            instance.parent_material = None
            # Empty slots (ErrorShader, wheel_badge2) have a name but no
            # material bundle. Report them as unresolved like other absent swatches.
            if not blob.stream._stream.getvalue():
                instance.params.shader_name = ""
                return
            if instance.name.lower().split("|")[0] == "backfacinggeo":
                instance.parent_material = _parent_material(ns, blob.stream)
            instance.params.deserialize(blob.stream)

        return load

    def model(self, data):
        model = self.ns["Modelbin"]()
        self.ns["s"] = self.ns["BinaryStream"](data)
        model.deserialize(self.ns["s"])
        return model


@dataclass(frozen=True)
class Spec:
    media: str
    ordinal: int
    make: str
    model: str
    year: int
    host: int
    tyre: tuple[int, int, int]
    tyre_model: str
    provenance: str
    speed_kmh: float | None
    tach_rpm: float | None
    rear_tyre: tuple[int, int, int] | None = None

    @property
    def display(self):
        return f"{self.year} {self.make} {self.model}"


def scene_file(ns, z, media):
    scene = ns["CarScene"]()
    stream = ns["BinaryStream"](z.read(member(z, media + ".carbin")))
    scene.deserialize(stream)
    if scene.media_name.casefold() != media.casefold() or stream.read():
        raise ValueError(f"{media}: inconsistent FH4 CarScene")
    return scene


def member(z, name):
    matches = [x for x in z.namelist() if x.casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"{z.filename}: expected one {name}")
    return matches[0]


def palette(data):
    """Every surveyed finish has one group 29, sometimes after other layers."""
    if data[:6] != b"burG\x01\x01" or data[20:26] != b"LCNM\x01\x01":
        raise ValueError("Expected ManufacturerColors v1.1")
    if len(data) < 44:
        raise ValueError("Truncated ManufacturerColors header")
    pos, size, raw = struct.unpack_from("<III", data, 32)
    if pos != 44 or not size or size != raw or len(data) != ((pos + size + 3) & ~3) or any(data[pos + size :]):
        raise ValueError("Bad ManufacturerColors payload")
    s = io.BytesIO(data[pos : pos + size])
    colours = []
    for seq in range(s.read(1)[0]):
        layers = s.read(1)
        if not layers or not layers[0]:
            raise ValueError("Missing primary colour")
        primary = []
        for _ in range(layers[0]):
            record = s.read(17)
            if len(record) != 17:
                raise ValueError("Truncated manufacturer colour")
            group, r, g, b, length = struct.unpack("<I3fB", record)
            ref = s.read(length).decode("ascii").lower()
            if len(ref) != length or not ref.endswith(".materialbin"):
                raise ValueError(f"Unexpected colour {ref}")
            if group != 29:
                continue
            if not all(0 <= c <= 1 for c in (r, g, b)):
                raise ValueError("Bad primary colour")
            primary.append(paint.ForzaColour(seq, tuple(round(c * 255) for c in (r, g, b)), "metallic" in ref, ""))
        if len(primary) != 1:
            raise ValueError("Expected one group 29 per finish")
        colours.extend(primary)
    if s.read():
        raise ValueError("Unread manufacturer colours")
    return colours


# Geometry groups for this scene. Main and driver-eye meshes come from the same car.
CABIN = {"CenterConsole", "Dash", "Details", "Floor", "Gauges", "Pillar", "Seats", "CenterStack", "InteriorLOD"}
PANELS = {
    "bumperf": "bumperFa",
    "bumperr": "bumperRa",
    "hood": "hooda",
    "hoodliner": "hooda",
    "headlightl": "headlightL",
    "headlightr": "headlightR",
    "glasslhl": "headlightL",
    "glassrhl": "headlightR",
    "trunk": "trunk",
    "trunkliner": "trunk",
    "wingmirrorl": "mirrorL",
    "wingmirrorr": "mirrorR",
    "glassf": "glassF",
    "glassr": "glassR",
    "glasslf": "glassLF",
    "glassrf": "glassRF",
    "steeringwheel": "steering_wheel",
    "exhaustr": "exhaust",
    "exhaustl": "exhaust",
}


PART_TYPES = {
    k.casefold(): k
    for k in CABIN
    | {
        "PrimaryLights",
        "SecondaryLights",
        "TireCompound",
        "Wheels",
        "Brakes",
        "BumperF",
        "BumperR",
        "ControlArm",
        "InteriorWindows",
        "Windows",
        "Plate",
    }
}
PART_TYPES.update(
    {
        "plates": "Plate",
        "seat": "Seats",
        "interior": "InteriorLOD",
        # Stock CarScene spelling typos on LOT_ExigeS_12 and FER_F40Competizione_89.
        "secondaylights": "SecondaryLights",
        "secondaryights": "SecondaryLights",
    }
)


def part_type(name):
    return PART_TYPES.get(name.casefold().replace("_", ""), name)


def section_name(kind, part):
    kind = part_type(kind)
    if kind in ("Wheels", "TireCompound", "Brakes"):
        return "wheel"
    if part in PANELS:
        return PANELS[part]
    if kind in CABIN or part.startswith("doorcard"):
        return "interior"
    if kind == "BumperF":
        return "bumperFa"
    if kind == "BumperR" and part != "trunkbay":
        return "bumperRa"
    if kind == "SecondaryLights":
        return "taillight"
    return "body"


# FH4 material names in the RX-7 stock scene to DSF converter semantics.
ROLES = {
    "carpaint": "body_fh4",
    "mirrorleft": "mirrorLeft",
    "mirrorright": "mirrorRight",
    "mirror_center": "mirrorMiddle",
    "chrome": "chrome",
    "gls_window": "window",
    "gls_winddow": "window",
    "gls_windsheild": "window",
    "red_glass": "detail_glass_red",
    "amber_glass": "detail_glass_amber",
    "clear_glass": "detail_glass_clear",
    "clearglass": "detail_glass_clear",
    "gls_sealedbeam_014": "glass",
    "gls_ridgesch1_003": "glass",
    "gls_patternch1_003": "glass",
    "gls_sealedbeam_014_custom": "glass",
    "gls_limotint": "black_glass",
    "blackglass": "black_glass",
    "gayge_001": "gauge_emissive",
}


# Functions explicitly named in FH4 lighting shader instances. CHMSL is the
# centre high-mounted stop lamp. Unlabelled material slots remain unclassified.
EMITTERS = {
    "brakelights": "tail_light",
    "turn_signal": "indicator_left",
    "reverse_lights": "reverse_light",
    "turnr": "indicator_right",
    "reverse": "reverse_light",
    "brake_and_headlight": "drlbrakered",
    "turnl": "indicator_left",
    "turnsignal": "indicator_left",
    "hl": "oldhead",
    "drl": "drlwhite",
    "driving_lights": "tail_light",
    "plate_light": "white_brake",
}


REAR_FUNCTIONS = {
    "(daytbra)": "drlbrakered",
    "(dayt)": "drlred",
    "(reverse)": "reverse_light",
    "_headbr": "drlbrakered",
    "_br": "tail_light",
    "_re": "reverse_light",
}


def labelled_lamp(kind, part, name, shader):
    # On the brick models the emissive surface is the outside lens. The
    # separate gls_backface_totalinternalreflection draw is its inside.
    if shader == "gls_ch1glossopacityemissive_lego":
        if kind == "PrimaryLights" and (
            name in {"projector_headlight", "projector_headlight_outer"}
            or (part in {"glasslhl", "glassrhl"} and name in {"gls_outer", "gls_outside", "gls_clear"})
        ):
            return "oldhead"
        if kind == "SecondaryLights" and part in {"glassltl", "glassrtl"} and name in {"gls_outer", "gls_ch1_flat"}:
            return "drlred"
    if kind == "SecondaryLights" and shader == "lbk_ch1normal_ch1illumination" and name.endswith("_tailbr"):
        return "drlbrakered"
    if kind == "PrimaryLights" and shader == "lbk_ch1normal_ch1illumination" and name.endswith("_custom_headhigh"):
        return "oldhead"
    if (shader or "").startswith("lighting_"):
        if kind == "PrimaryLights" and part in {"barlightcf", "barlightcbulbs"}:
            return "oldhead"
        if kind == "SecondaryLights" and (
            part.startswith("bartaillight") or (part.startswith("taillight") and name == "emmisive")
        ):
            return "drlred"
        if "turn" in name and part.endswith(("l", "r")):
            return "indicator_right" if part.endswith("r") else "indicator_left"
        if kind == "PrimaryLights" and part.startswith("headlight") and "head" in name:
            return "oldhead"
        if kind == "SecondaryLights":
            if "reverse" in name:
                return "reverse_light"
            if "brake" in name or name.endswith(("_tailbr", "_br")):
                return "drlbrakered" if "tail" in name else "tail_light"
            if "tail" in name or name.endswith(("_head", "_headlight")) or name == "hl":
                return "drlred"
    return None


def lamp_role(kind, part, name, shader, *, fields=None, controller=None):
    if labelled := labelled_lamp(kind, part, name, shader):
        return labelled
    if kind == "PrimaryLights":
        if name == "gls_sealedbeam_014":
            return "oldhead"
        if shader.startswith("lighting_") and (
            name.endswith(("_head", "(headlight)"))
            or (
                controller not in ("drlwhite", "fogwhite")
                and (
                    (part.startswith("headlight") and "drl" not in name)
                    or part in {"headlightlbulbs", "headlightrbulbs"}
                )
            )
        ):
            return "oldhead"
    if kind != "SecondaryLights":
        return None
    if fh4_lamps.plate_light(part, name, shader, fields):
        # Like disc numplate, retain the surface without a DSF light slot while
        # preserving technique_source(...) == "numplate" for plates.py's lamp cues.
        return "dsf_trim_art~numplate"
    if "bulbs" in part:
        if name.endswith("_custom_tail"):
            return "drlred"
        if name.endswith("_custom_brake"):
            return "tail_light"
        if name.endswith("_custom_reverse"):
            return "reverse_light"
    if shader.startswith("lighting_"):
        if part == "taillightchmsl" and controller not in ("reverse_light", "fogred"):
            return "tail_light"
        return next((role for suffix, role in REAR_FUNCTIONS.items() if name.endswith(suffix)), None)
    return None


# PC glass shader tint on the light assembly's glass and lens meshes.
# Keep emissive bulbs and LEGO's combined emitter/glass on their own routes.
# See research/fh4-lenses.md.
GLASS_TINT = 421910975
# gls_ch1normmaskglossch2norm CB0[0][0] and [13].x, see fh4-lenses.md.
PATTERN_GLASS = "gls_ch1normmaskglossch2norm"
PATTERN_TINT = 1833211687
PATTERN_MASK_ENABLED = 1037986871
# glm_ch1_illuminatingglass_ch1mask CB0[0][1] and [11].w (fh4-lenses.md).
EMISSION_COLOUR = 2614023278
EMISSION_RGB_MAP = 4285001346
# Also used by gls_ch1glossopacityemissive (CBMP/TXMP, fh4-lenses.md).
LENS_MASK_ENABLED = 3570293091
LENS_MASK = 3243737750
LENS_MIN = 4148941383
LENS_TILING = 4083908582
ILLUMINATING_GLASS = frozenset(
    {
        "glm_ch1_illuminatingglass",
        "glm_ch1_illuminatingglass_ch1mask",
        "glm_ch2_illuminatingglass_ch1mask",
    }
)
# Free strip below the rivet and heater masks, above the solid swatches
# (research/fh4-lenses.md). Each binding keeps its source resolution.
LENS_STRIP_X = 1280
LENS_CELL = 256
LENS_SHADERS = {
    "gls_ch1glossopacityemissive",
    "gls_ch2glossopacityemissive",
    "int_gls_ch1glossopacityemissive",
    "glm_ch1bumpglass",
    "rad_gls_ch2bumpglass",
    "rad_glm_ch1bumpglass",
}
SIDEMARKER_COVER_KINDS = frozenset({"bumperf", "bumperr", "fenders", "doors", "platform"})


def lamp_cover(kind, part):
    return kind in ("PrimaryLights", "SecondaryLights") and part.startswith(("glass", "lens"))


def sidemarker_cover(kind, part):
    return kind.casefold() in SIDEMARKER_COVER_KINDS and part.startswith(("glass", "lens")) and "sidemarker" in part


def passive_pattern_lens(kind, part, mat):
    # The mask blends two tints. The independent [15].z switch enables
    # indexed emission. Require both switches explicitly off.
    fields = mat.params.parameters
    return (
        mat.params.shader_name == PATTERN_GLASS
        and (lamp_cover(kind, part) or sidemarker_cover(kind, part))
        and PATTERN_TINT in fields
        and getattr(fields.get(PATTERN_MASK_ENABLED), "value", None) is False
        and getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is False
    )


def constant_transmission(fields, sheets):
    switch = getattr(fields.get(LENS_MASK_ENABLED), "value", None)
    if switch is False:
        return True
    # max(T9.r, 1) is constant for the stock BC4_UNORM masks. Float
    # textures can exceed one, so check the actual binding.
    if switch is not True or getattr(fields.get(LENS_MIN), "value", None) != 1.0:
        return False
    path = getattr(fields.get(LENS_MASK), "path", None)
    return bool(path and sheets is not None and sheets.bc4_size(path) is not None)


def zero_emission_cover(kind, part, mat):
    # In the scalar branch the shader multiplies the mask by this RGB
    # before the controller and angle terms. See fh4-lenses.md.
    if mat.params.shader_name not in ILLUMINATING_GLASS or not lamp_cover(kind, part):
        return False
    fields = mat.params.parameters
    colour = getattr(fields.get(EMISSION_COLOUR), "value", None)
    return (
        getattr(fields.get(GLASS_TINT), "value", None) is not None
        and getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is True
        and getattr(fields.get(EMISSION_RGB_MAP), "value", None) is False
        and colour is not None
        and colour[:3] == (0.0, 0.0, 0.0)
    )


def lens_key(fields):
    return fields[LENS_MASK].path.casefold(), fields[GLASS_TINT].value, fields[LENS_MIN].value


def inset_lens_uv(model, mesh, size, *, wrapped=False):
    # R16G16_UNORM maps [0, 1] to offset + scale * [0, 1] before
    # the importer's V flip. Keep the base mip's whole bilinear footprint
    # inside the tile so atlas_uv needs no clamp or repeat cuts.
    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get("TEXCOORD0")
    if getattr(uv, "format", None) != 35 or not mesh.uv_transforms or mesh.uv_transforms[0] is None:
        return False
    # A periodic copy on either side. Leave the bilinear half texel
    # plus half a texel for binary16 rounding at 2048 (fh4-lenses.md).
    return all(
        min(edge, 1 - edge) * length >= (1.0 - length if wrapped else 0.5)
        for (offset, scale), length in zip(mesh.uv_transforms[0], size, strict=True)
        for edge in (offset, offset + scale)
    )


def variable_transmission(fields):
    # Clamp T9.r from below before multiplying by the linear tint.
    # Only unit tiling is verified here. Zero tiling samples a wrapped corner.
    minimum = getattr(fields.get(LENS_MIN), "value", None)
    return (
        getattr(fields.get(LENS_MASK_ENABLED), "value", None) is True
        and minimum is not None
        and 0.0 <= minimum < 1.0
        and getattr(fields.get(LENS_TILING), "value", None) == (1.0, 1.0)
        and bool(getattr(fields.get(LENS_MASK), "path", None))
    )


def zero_emission_lens(kind, part, mat, sheets):
    if not zero_emission_cover(kind, part, mat):
        return False
    fields = mat.params.parameters
    return constant_transmission(fields, sheets) or (
        sheets is not None and variable_transmission(fields) and lens_key(fields) in sheets.variable_lenses
    )


def masked_lens(mat):
    if mat.params.shader_name in ILLUMINATING_GLASS:
        return variable_transmission(mat.params.parameters)
    switch = mat.params.parameters.get(LENS_MASK_ENABLED)
    return mat.params.shader_name == "gls_ch1glossopacityemissive" and switch is not None and switch.value


def lens_filter(src, tint, minimum):
    """Bake the PC glass shader's red mask and linear tint before sRGB encoding."""
    red = src if src.mode == "L" else src.getchannel("R")
    # Pillow marks DXGI BC7_UNORM_SRGB with gamma metadata. Its bytes
    # are still encoded. BC4_UNORM and RGBA8_UNORM are linear samples.
    values = [i / 255 for i in range(256)]
    if "gamma" in src.info:
        values = [paint.srgb_to_linear(v) for v in values]
    channels = [red.point([round(paint.linear_to_srgb(c * max(v, minimum)) * 255) for v in values]) for c in tint[:3]]
    return Image.merge("RGB", channels).convert("RGBA")


def atlas_uv(uv, x, y, w, h):
    # Keep the bilinear footprint within this image, including both edges.
    pixels = np.clip(uv * (w, h), 0.5, (w - 0.5, h - 0.5))
    return [((x + u) / SIZE, (y + h - v) / SIZE) for u, v in pixels]


def emitter_role(kind, part, name, params):
    controller = fh4_lamps.emitter(kind, part, name, params)
    # Sided turns identify the bulb even inside a headlight or bumper assembly.
    # The generic headlight and unsided turn defaults below lose that detail.
    if controller in ("indicator_left", "indicator_right", "slinlorange", "slinrorange"):
        return controller
    if lamp := lamp_role(kind, part, name, params.shader_name, fields=params.parameters, controller=controller):
        # A generic red running/tail fallback yields to an indexed running,
        # tail/brake, reverse or rear-fog controller. Keep explicit named roles.
        if lamp == "drlred" and controller in ("taillightst", "taillight2S", "reverse_light", "fogred"):
            return controller
        return lamp
    if name == "turn_signal" and part.endswith("r"):
        return "indicator_right"
    if name in EMITTERS:
        return EMITTERS[name]
    return controller


# Inward and outward copies use distinct windings. These are the pane
# programs, separate from trim, edge glass and decals (research/fh4-glass.md).
PANE_SHADERS = {
    "car_windsheild",
    "car_windsheild_interior",
    "car_windsheild_lego",
    "car_windsheild_interior_lego",
    "car_window",
    "car_window_interior",
    "car_rearglass",
}
EDGE_GLASS = {
    "int_simpleglass",
    "w_int_simpleglass",
    "int_simpleglass_lego",
    "int_gls_ch1glossopacityemissive",
    "int_gls_ch2glossopacityemissive",
}


def clear_window_view(kind, mat):
    # A Windows attachment can carry both windings of the same pane.
    # These slots use the transmissive PC pass, unlike arbitrary meshes
    # called gls_clear. See fh4-glass.md, "Two-channel window glass".
    if kind == "Windows" and mat.params.shader_name == "gls_ch2glossopacityemissive":
        slot = mat.name.lower().split("|")[0]
        return {"gls_clear": EXTERIOR, "gls_clear_inside": COCKPIT}.get(slot)
    return None


def pane_position(part, shader):
    pos = part.strip().lower().removesuffix("int")
    if pos in ("glasslfsmall", "glassrfsmall"):
        return pos.removesuffix("small")
    return "glassf" if pos == "glassc" and shader == "car_windsheild" else pos


def inner_panes(parts):
    positions = set()
    for kind, model, mask, *_ in parts:
        if kind != "InteriorWindows" or not model.draw_groups & COCKPIT:
            continue
        for m in model.meshes:
            if m.material_id < 0 or not m.render_pass & 16 or not m.levels_of_detail & mask & LOD0:
                continue
            shader = model.materials[m.material_id].params.shader_name
            if shader in PANE_SHADERS:
                positions.add(pane_position(m.name.split("_")[0].lower(), shader))
    return positions


def window_role(kind, shader, part):
    if kind == "InteriorWindows" and shader == WINDSCREEN_LIVERY:
        return "dsf_trim_art"  # Only an opaque strip can pass driver_draw.
    if shader == "carmirrors":
        # Both sides can share one material called mirrorleft.
        return {"wingmirrorl": "mirrorLeft", "wingmirrorr": "mirrorRight", "rearviewmirror": "mirrorMiddle"}.get(part)
    if kind == "InteriorWindows" and (shader in PANE_SHADERS or shader in EDGE_GLASS):
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if kind == "Windows" and shader in PANE_SHADERS:
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if shader == "car_windsheild" and part == "glassf":
        return "frontwindow"
    # Both glass programs bind the same tint and write the same transmission
    # target. Use the shader before a slot name such as gls_clear (fh4-glass.md).
    if shader == "car_rearglass" and part in ("glassr", "trunkglass"):
        return "window"
    if shader in ("car_window", "car_windsheild") and part.startswith("glass"):
        return "window"
    return None


def role(kind, part, mat, *, sheets=None):
    kind = part_type(kind)
    name = mat.name.lower().split("|")[0]
    if kind == "TireCompound":
        return "tire"
    if kind == "Brakes":
        return "inner_rim"
    if kind == "Wheels":
        return "rim" if name == "wheel_emblem" else name
    shader = mat.params.shader_name
    if clear_window_view(kind, mat):
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if pane := window_role(kind, shader, part):
        return pane
    if name == "brake_and_tail_light":
        return "drlbrakered"
    if gauge_art(mat, sheets):
        return "gauge_emissive"
    if name in ART and name != "gayge_001" and ART[name][0] in mat.params.parameters:
        return "cockpit_badge"
    if lamp := emitter_role(kind, part, name, mat.params):
        return lamp
    if (
        (lamp_cover(kind, part) or (sidemarker_cover(kind, part) and not masked_lens(mat)))
        and shader in LENS_SHADERS
        and GLASS_TINT in mat.params.parameters
    ):
        return "detail_glass_fh4"
    if name in {"gls_clear", "backfacinggeo"}:
        return None
    if name == "gls_winddow" and part == "glassf":
        return "frontwindow"
    return ROLES.get(name) or fallback_role(kind, part, mat, sheets)


# FH4 specificuse/ and interior_donotuse/ cavity-backing library materials
# (confirmed-static across all 759 stock player scenes, research/fh4-views.md).
# Every simplediffuse / zeroblack draw on a backfacingGeo slot inherits from
# these backing materials; other MATI parents are real authored surface
# materials whose DCC slot happened to be named backfacingGeo.
BACKING_PARENTS = frozenset({"backfacinggeo", "zeroblack", "frame"})
BACKING_SHADERS = frozenset({"simplediffuse", "zeroblack"})


def _parent_material(ns, stream):
    start = stream.tell()
    bundle = ns["Bundle"]()
    bundle.deserialize(stream)
    stream.seek(start)
    blobs = bundle.blobs[ns["Tag"].MATI] or bundle.blobs[ns["Tag"].MATL]
    if not blobs:
        return None
    return blobs[0].stream.read_7bit_string()


def cockpit_backfacing_role(kind, part, mesh, mat, *, sheets=None):
    """Recover cockpit-only opaque draws whose DCC slot is named backfacingGeo
    but whose MATI parent is a real authored surface material (research/fh4-views.md)."""
    if mesh.render_pass != 0x11 or mat.name.lower().split("|")[0] != "backfacinggeo":
        return None
    parent = getattr(mat, "parent_material", None)
    if not parent:
        return None
    stem = parent.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".materialbin")
    shader = (mat.params.shader_name or "").lower()
    if stem in BACKING_PARENTS or shader in BACKING_SHADERS:
        return None
    if stem == "chrome" and fm.is_cockpit_exterior(section_name(kind, part)):
        return "chrome"
    # Require a resolved diffuse swatch so bare-metal shaders without a colour
    # decoder (ext_simplemetal / m_ch2normglossalphaemissive) never fall back to white.
    if sheets is None or swatch(sheets.ns, mat) is None:
        return None
    if stem in ("blackglass", "gls_limotint"):
        return "black_glass"
    return fallback_role(kind, part, mat, sheets)


def _mesh_role(kind, part, mesh, mat, lods, driver, inserts, sheets):
    insert = lods and kind == "Windows" and part in inserts and mat.params.shader_name == "int_simpleglass"
    tech = "window" if insert else role(kind, part, mat, sheets=sheets)
    if not tech and driver:
        # Keep exterior draws (lods) untouched so damage panels and fh4_backing stay intact.
        tech = cockpit_backfacing_role(kind, part, mesh, mat, sheets=sheets)
        if tech:
            return tech, [], True
    return tech, lods, False


def fallback_role(kind, part, mat, sheets):
    if section_name(kind, part) in ("interior", "steering_wheel"):
        return "interior"
    if getattr(mat, "primary_paint", False):
        return "body_fh4"
    # car_limotintglass writes only the opaque reflection target. Reuse the
    # named gls_limotint technique for unnamed exterior trim (fh4-glass.md).
    if mat.params.shader_name == "car_limotintglass":
        return "black_glass"
    if passive_pattern_lens(kind, part, mat) or zero_emission_lens(kind, part, mat, sheets):
        return "detail_glass_fh4"
    return "dsf_trim_art"


def swatch(ns, mat):
    if (colour := getattr(mat, "wheel_paint", None)) is not None:
        return tuple(round(paint.linear_to_srgb(x) * 255) for x in colour[:3])
    # This reflection-only program has no diffuse term (fh4-glass.md).
    # Cockpit trim samples the sheet, including the black_glass technique.
    if mat.params.shader_name == "car_limotintglass":
        return (0, 0, 0)
    keys = ns["ShaderParameterName"]
    params = mat.params.parameters
    # Named diffuse constants from the reference reader, then the glass tint.
    for k in (
        keys.DiffuseColorAColorParam,
        keys.ColorColorParam,
        keys.ColorGroupColorParam,
        keys.DiffuseColorGroupColorParam,
        keys.DiffuseColorColorParam,
        keys.UniqueBaseColorColorParam,
        keys.PaintColorGroupColorParam,
        keys.PaintColorColorParam,
        GLASS_TINT,
        3272132913,  # RX-7 turn_signal and wheel_emblem RGBA
    ):
        if k in params:
            return tuple(round(paint.linear_to_srgb(x) * 255) for x in params[k].value[:3])
    return None


# FH4 RX-7 int_gauges / int_symbols diffuse and int_ch1_normdiffuseopacity mask hashes.
# Sheet layout is internal. Leave the bottom 256 rows for solid swatches.
DIFFUSE = 2165207588
OPACITY = 1770825295
SIZE = 2048
ART = {
    "gayge_001": (DIFFUSE, 0, 0, 2048, 1024),
    "symbols": (DIFFUSE, 0, 1024, 768, 768),
    "symbols_embossed": (OPACITY, 768, 1024, 512, 512),
    "leather_embossedch1_001": (OPACITY, 768, 1536, 512, 128),
    "int_symbolscustom_001": (OPACITY, 1280, 1024, 256, 256),
    "rivet_003": (OPACITY, 1280, 1280, 256, 256),
    "heater_mask": (OPACITY, 1536, 1024, 512, 512),
}


def gauge_art(mat, sheets=None):
    if sheets is not None:
        printed = getattr(sheets, "printed_gauges", None)
        if isinstance(printed, dict) and id(mat) in printed:
            return True
    texture = mat.params.parameters.get(DIFFUSE)
    return texture is not None and "gauges_diff" in texture.path.lower()


def _load_texture(ns, path, cache=None):
    key = path.casefold()
    if cache is not None and key in cache:
        return cache[key]
    try:
        texture = ns["Texture"].from_path(path)
    except KeyError:
        texture = None
    if cache is not None:
        cache[key] = texture
    return texture


def gauge_face(ns, path, size, *, draws=None, cache=None):
    """int_gauges t16 with the t17 light controller off (research/fh4-dials.md)."""
    from dsfforza.convert.fh4_dials import decode_face

    texture = _load_texture(ns, path, cache)
    if texture is None:
        return None
    return decode_face(texture.buffer, size, draws=draws)


def signed_mask(data):
    """DXGI_FORMAT_BC4_SNORM, D3D block palette and 3-bit selectors, as opacity."""
    height, width = struct.unpack_from("<II", data, 12)
    rows, cols = (height + 3) // 4, (width + 3) // 4
    blocks = np.frombuffer(data, dtype="<u8", count=rows * cols, offset=148)
    a, b = (np.maximum(-127, ((blocks >> shift) & 255).astype(np.int8).astype(np.float64)) for shift in (0, 8))
    palette = [a, b]
    for i in range(1, 7):
        high = ((7 - i) * a + i * b) / 7
        low = ((5 - i) * a + i * b) / 5 if i < 5 else (-127 if i == 5 else 127)
        palette.append(np.where(a > b, high, low))
    selectors = (blocks[:, None] >> (16 + np.arange(16, dtype=np.uint64) * 3)) & 7
    pixels = np.take_along_axis(np.stack(palette, axis=1), selectors.astype(np.intp), axis=1)
    pixels = pixels.reshape(rows, cols, 4, 4).transpose(0, 2, 1, 3).reshape(rows * 4, cols * 4)
    return Image.fromarray(np.rint(np.clip(pixels[:height, :width] / 127, 0, 1) * 255).astype(np.uint8))


EXTERIOR = 0x01
COCKPIT = 0x02
LOD0 = 0x02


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


# int_simpleglass CBMP bytes 0, 16, 20 and 24 in the clear instrument pass
# (0x1c). The shader uses (1 - CB0[0][1].y) * tint in transmission.
# See #967 and #1006 for the source surveys and vanilla Zonda's chassis-linked cover.
CLEAR_GAUGE_GLASS = {
    GLASS_TINT: (1.0, 1.0, 1.0, 1.0),
    1087173465: 0.25,
    3255745165: float(np.float32(0.02)),
    3179414405: 1.0,
}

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


def _clear_gauge_glass(mat, render_pass: int | None) -> bool:
    shader = mat.params.shader_name
    params = mat.params.parameters
    if render_pass == 0x1C and shader == "int_simpleglass":
        return {key: getattr(p, "value", None) for key, p in params.items()} == CLEAR_GAUGE_GLASS
    if render_pass == 0x3C and shader == "gls_ch2glossopacityemissive":
        return all(
            key in params and getattr(params[key], "value", None) == value
            for key, value in CLEAR_GAUGE_GLASS_CH2.items()
        )
    return False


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
    if (
        tech == "interior"
        and kind in ("Dash", "Gauges", "CenterStack", "CenterConsole")
        and _clear_gauge_glass(mat, render_pass)
    ):
        # Preserve the named pair for pod/cluster deduplication. Other
        # instrument covers get their own glass section, never a window link.
        if (kind, part) in (("Gauges", "glassgaugecluster"), ("Dash", "glassgaugepod")):
            return part + "_fh4", "glass"
        if name == "interior" and source is not None and _fixed_instrument_cover(source):
            return f"glass_{part}_fh4", "glass"
    if tech == "detail_glass_fh4":
        # The native lens passes exist only outside. DSF's cockpit glass
        # recognises lamp covers by technique, glass_link by section name.
        return ("light_cover" if name == "body" else name), "glass"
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
        path
        and path.replace("\\", "/").casefold().startswith("game:/media/cars/_library/textures/shiftpatterns/swatches/")
        and getattr(fields.get(HEATER_USE_DIFFUSE), "value", None) is True
        and getattr(fields.get(HEATER_ZERO_DIFFUSE), "value", None) is False
        and getattr(fields.get(HEATER_USE_OPACITY), "value", None) is True
        and getattr(fields.get(SHIFT_TILING), "value", None) == (1, 1)
    ):
        return path
    return None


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


# int_ch1_windshieldlivery_001 CBMP bytes 0, 36, 48 and 52, TXMP t17.
# See research/fh4-glass.md, "Interior windscreen liveries".
WINDSCREEN_LIVERY = "int_ch1_windshieldlivery_001"
BANNER_BASE = 2561877057
BANNER_OPACITY = 65870207
BANNER_USE_MASK = 3073366582
BANNER_FORCE_COVERAGE = 1395131121
BANNER_DIFFUSE = 4238628311


def opaque_banner(mat):
    """Only the forced-coverage branch can guarantee opacity at every mip."""
    fields = mat.params.parameters
    return (
        getattr(mat, "banner_flags", None) == 0
        and getattr(fields.get(BANNER_FORCE_COVERAGE), "value", None) is True
        and getattr(fields.get(BANNER_OPACITY), "value", None) == 1
        and getattr(fields.get(BANNER_USE_MASK), "value", None) is False
        and getattr(fields.get(BANNER_BASE), "value", None) is not None
        and bool(getattr(fields.get(BANNER_DIFFUSE), "path", None))
    )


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
    if kind not in ("Windows", "InteriorWindows"):
        return True
    shader = mat.params.shader_name
    if shader == WINDSCREEN_LIVERY:
        return kind == "InteriorWindows" and opaque_banner(mat)
    if shader in PANE_SHADERS:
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
        driver = driver and driver_draw(kind, part, mesh, mat, panes)
        if lods or driver:
            yield mesh, part, mat, lods, driver


def view_lods(kind, groups, mask):
    """The driving views share one source detail level, not one parts list."""
    exterior = exterior_lods(mask) if groups & EXTERIOR and kind != "InteriorWindows" else []
    return exterior, bool(groups & COCKPIT and mask & LOD0)


def exterior_lods(mask):
    # The closest exterior uses FH4 LOD0. The other four use matching
    # numbered coarser LODs. Count only those same draws when packing art.
    return [lod for lod in (1, 2, 3, 4, 5) if mask & (2 << (0 if lod == 1 else lod))]


class Sheets:
    """In-memory diffuse textures, kept out of the disc cache."""

    def __init__(self, ns):
        self.ns = ns
        self.cells = {}
        self.lens_cells = {}
        self.wrapped_lenses = set()
        self.variable_lenses = set()
        self.images = {}
        self.paths = {}
        self.counts = defaultdict(int)
        self.unresolved = set()
        self.printed_gauges = {}
        self.shift_patterns = {}
        self.gauge_window = None
        self.private_gauge = None

    @property
    def printed_gauge(self):
        return next(iter(self.printed_gauges.values())) if len(self.printed_gauges) == 1 else None

    def plan(self, parts, panes):
        # Count actual source images before allocating any UVs. A family owns
        # its ART rectangle, divided into independent cells when needed.
        paths = defaultdict(set)
        existing = set()
        candidates = defaultdict(list)
        gauges = []
        dash_gauges = []
        patterns = defaultdict(list)
        other_gayge = False
        other_mats = set()
        for kind, model, mask, *_ in parts:
            for mesh, part, mat, _, driver in selected_meshes(kind, model, mask, panes):
                if path := shift_pattern_path(mesh, mat):
                    patterns[path].append((model, mesh))
                is_ig = getattr(mat.params, "shader_name", None) == "int_gauges"
                if kind == "Gauges" and is_ig:
                    # An exterior-only mesh can reuse the same material with other UVs.
                    gauges.append((model, mesh, mat) if driver else None)
                elif kind == "Dash" and is_ig and driver:
                    dash_gauges.append((model, mesh, mat))
                else:
                    other_mats.add(id(mat))
                if lamp_cover(kind, part) and masked_lens(mat):
                    fields = mat.params.parameters
                    tech = role(kind, part, mat)
                    if tech == "detail_glass_fh4":
                        existing.add(lens_key(fields))
                    elif tech == "dsf_trim_art" and zero_emission_cover(kind, part, mat):
                        candidates[lens_key(fields)].append((model, mesh, fields[LENS_MASK].path))
                slot_name = mat.name.lower().split("|")[0]
                name = "gayge_001" if gauge_art(mat) else slot_name
                if name == "gayge_001" and (
                    slot_name == "gayge_001" or not (driver and is_ig and kind in ("Gauges", "Dash"))
                ):
                    other_gayge = True
                if opacity := heater_mask(part, mat):
                    paths["heater_mask"].add(opacity.path.casefold())
                if name in ART and (param := mat.params.parameters.get(ART[name][0])):
                    paths[name].add(param.path.casefold())
        # Preserve the existing layout on cars whose gauge art is already fully
        # covered. Unify duplicate-GUID Gauges, shared-t16 Dash, or lone Dash
        # int_gauges draws only when they share one exact t16 window.
        if not other_gayge and all(g is not None and id(g[2]) not in other_mats for g in gauges):
            dash_gauges = [d for d in dash_gauges if id(d[2]) not in other_mats]
            has_uncovered = any(not gauge_art(mat) for _, _, mat in (*gauges, *dash_gauges))
            if has_uncovered and (gauges or dash_gauges):
                self.plan_gauges(gauges, dash_gauges, paths)
        self.plan_shift_patterns(patterns, paths)
        self.counts.update({name: len(group) for name, group in paths.items()})
        self.plan_lenses(existing, candidates)

    def plan_shift_patterns(self, patterns, paths):
        from dsfforza.convert.fh4_dials import joint_gauge_window

        for path, draws in patterns.items():
            texture = _load_texture(self.ns, path)
            if texture is None:
                continue
            data = texture.buffer
            # DDS_HEADER_DXT10.dxgiFormat = BC7_UNORM_SRGB. Pillow returns
            # the encoded RGB bytes and linear alpha, ready for DSF's sRGB read.
            if data[:4] != b"DDS " or data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 99):
                continue
            height, width = struct.unpack_from("<II", data, 12)
            if not width or not height or len(data) < 148 + ((width + 3) // 4) * ((height + 3) // 4) * 16:
                continue  # Complete base level, 16 bytes per 4x4 BC7 block.
            image = Image.open(io.BytesIO(data))
            # Borrow only unused symbol cells, smallest first. One native
            # periodic window per binding, shared only by the selected meshes.
            for name in ("int_symbolscustom_001", "symbols_embossed"):
                if name in paths:
                    continue
                _, x, y, w, h = ART[name]
                window = joint_gauge_window(draws, image.size, (w, h))
                if window is not None:
                    self.images[x, y] = window.repeat(image)
                    paths[name].add(path.casefold())
                    for _, mesh in draws:
                        self.shift_patterns[id(mesh)] = (window, (x, y))
                    break

    @staticmethod
    def _gauge_path(mesh, mat):
        fields = mat.params.parameters
        path = getattr(fields.get(DIFFUSE), "path", None)
        # int_gauges.shaderbin CBMP 0x5e4, diffuse tiling at byte 16.
        if not path or mesh.render_pass != 0x38 or getattr(fields.get(1972415244), "value", None) != (1, 1):
            return None
        if mat.name.lower().split("|")[0] in ART:
            return None  # The draw already has a different allocation.
        return path

    def _resolve_gauge_group(self, draws, size, cache):
        from dsfforza.convert.fh4_dials import resolve_shared_face

        by_path = defaultdict(list)
        paths_for = []
        for model, mesh, mat in draws:
            path = self._gauge_path(mesh, mat)
            if path is None:
                return None, None
            key = path.casefold()
            by_path[key].append((model, mesh))
            paths_for.append((model, mesh, path, key))
        decoded = {}
        for key, group_draws in by_path.items():
            raw_path = next(p for _, _, p, k in paths_for if k == key)
            image = gauge_face(self.ns, raw_path, size, draws=group_draws, cache=cache)
            if image is None:
                return None, None
            decoded[key] = (image, raw_path)
        if len(decoded) == 1:
            return next(iter(decoded.values()))
        entries = [
            (model, mesh, decoded[key][0], getattr(cache.get(key), "guid", None)) for model, mesh, _, key in paths_for
        ]
        chosen = resolve_shared_face(entries)
        if chosen is None:
            return None, None
        chosen_path = next(p for im, p in decoded.values() if im is chosen)
        return chosen, chosen_path

    def _gauge_group_window(self, draws, image_size, capacity):
        from dsfforza.convert.fh4_dials import joint_gauge_window

        if all(inset_lens_uv(model, mesh, image_size) for model, mesh, _ in draws):
            return None, True
        window = joint_gauge_window([(model, mesh) for model, mesh, _ in draws], image_size, capacity)
        return window, window is not None

    def plan_gauges(self, gauges, dash_gauges, paths):
        _, x, y, w, h = ART["gayge_001"]
        capacity = (w, h)
        cache = {}
        primary_ids = {id(mat) for _, _, mat in gauges}
        primary = [*gauges, *(d for d in dash_gauges if id(d[2]) in primary_ids)] if gauges else list(dash_gauges)
        secondary = [d for d in dash_gauges if id(d[2]) not in primary_ids] if gauges else []
        image, chosen_path = self._resolve_gauge_group(primary, capacity, cache)
        if image is None:
            return
        window, ok = self._gauge_group_window(primary, image.size, capacity)
        if not ok:
            if gauges and len(primary) == 1 and "gayge_001" not in paths:
                self.private_gauge = PrivateGauge.from_overflow(primary[0][0], primary[0][1], image, capacity)
            return
        group = list(primary)
        by_mat = defaultdict(list)
        for draw in secondary:
            by_mat[id(draw[2])].append(draw)
        for mat_draws in by_mat.values():
            trial = [*group, *mat_draws]
            trial_image, trial_path = self._resolve_gauge_group(trial, capacity, cache)
            if trial_image is None:
                continue
            trial_window, trial_ok = self._gauge_group_window(trial, trial_image.size, capacity)
            if not trial_ok:
                continue
            group, image, chosen_path, window = trial, trial_image, trial_path, trial_window
        legacy = {id(mat) for _, _, mat in (*gauges, *dash_gauges) if gauge_art(mat)}
        chosen_ids = {id(mat) for _, _, mat in group}
        if legacy and (not legacy <= chosen_ids or len(chosen_ids) <= len(legacy)):
            return
        self.gauge_window = window
        self.printed_gauges = {id(mat): mat for _, _, mat in group}
        self.images[x, y] = image if window is None else window.repeat(image)
        paths["gayge_001"] = {chosen_path.casefold()}

    def plan_lenses(self, existing, candidates):
        fits = set()
        wrapped = set()
        for key, draws in candidates.items():
            size = self.bc4_size(draws[0][2])
            if size is None or not all(0 < length <= LENS_CELL for length in size):
                continue
            if all(inset_lens_uv(model, mesh, size) for model, mesh, _ in draws):
                fits.add(key)
            elif (
                key not in existing
                and 3 * max(size) <= LENS_CELL
                and all(inset_lens_uv(model, mesh, size, wrapped=True) for model, mesh, _ in draws)
            ):
                wrapped.add(key)
        # Even an unused source cell can move existing filters in the
        # packed DSF atlas (fh4-lenses.md). Only use an empty strip.
        capacity = (SIZE - LENS_STRIP_X) // LENS_CELL
        self.variable_lenses = fits if len(existing | fits) <= capacity else set()
        self.wrapped_lenses = wrapped if not existing and not fits and len(wrapped) <= capacity else set()
        self.variable_lenses.update(self.wrapped_lenses)

    def bc4_size(self, path):
        try:
            dds = self.ns["Texture"].from_path(path)
        except KeyError:
            return None  # unresolved library reference
        if dds is None:
            return None
        data = dds.buffer
        # DDS_HEADER_DXT10.dxgiFormat at byte 128, DXGI_FORMAT_BC4_UNORM.
        if data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 80):
            return None
        # DDS_HEADER.dwHeight and dwWidth follow the magic, size and flags.
        height, width = struct.unpack_from("<II", data, 12)
        return width, height

    def texture(self, path):
        dds = self.ns["Texture"].from_path(path)
        # DDS_HEADER_DXT10 starts after magic plus the 124-byte DDS_HEADER.
        data = dds.buffer
        if data[84:88] == b"DX10":
            fmt = struct.unpack_from("<I", data, 128)[0]
            if fmt == 81:
                return signed_mask(data)
            # BC1/2/3_UNORM_SRGB share UNORM block layouts (DXGI_FORMAT).
            # Pillow needs the linear format tag to return the encoded bytes.
            if fmt in (72, 75, 78):
                data = bytearray(data)
                struct.pack_into("<I", data, 128, fmt - 1)
        return Image.open(io.BytesIO(data))

    def lens_uv(self, params, samples):
        key = lens_key(params)
        wrapped = key in self.wrapped_lenses
        cell = self.lens_cells.setdefault(key, len(self.lens_cells))
        pos = LENS_STRIP_X + cell * LENS_CELL, 1536
        if pos not in self.images:
            src = self.texture(params[LENS_MASK].path)
            if max(src.size) > LENS_CELL or pos[0] + src.width > SIZE:
                raise ValueError("FH4 lamp mask exceeds sheet space")
            _, tint, minimum = key
            image = lens_filter(src, tint, minimum)
            if wrapped:
                image = Image.fromarray(np.tile(np.asarray(image), (3, 3, 1)))
            self.images[pos] = image
        if wrapped:
            # Keep the unwrapped interpolation across each triangle.
            samples = (samples + 1) / 3
        return atlas_uv(samples, *pos, *self.images[pos].size)

    def uv(self, mat, model, start, count, *, samples=None, heater=False, lamp_lens=False):
        if lamp_lens:
            # The native filter multiplies by the sampled RGB. Encode the
            # linear tint once for the Lights sRGB sampler.
            if masked_lens(mat):
                return self.lens_uv(mat.params.parameters, samples)
            key = PATTERN_TINT if mat.params.shader_name == PATTERN_GLASS else GLASS_TINT
            tint = mat.params.parameters[key].value
            rgb = tuple(round(paint.linear_to_srgb(c) * 255) for c in tint[:3])
            return self.solid(rgb, count)
        if id(mat) in self.printed_gauges:
            _, x, y, _, _ = ART["gayge_001"]
            uv = np.asarray(model.uvs[0][start : start + count], dtype=float) if samples is None else samples
            if self.gauge_window is not None:
                return [tuple(p) for p in (self.gauge_window.pixels(uv) + (x, y)) / SIZE]
            return atlas_uv(uv, x, y, *self.images[x, y].size)
        name = "heater_mask" if heater else mat.name.lower().split("|")[0]
        params = mat.params.parameters
        if gauge_art(mat, self):
            name = "gayge_001"
        if name in ART and ART[name][0] in params:
            key, x, y, w, h = ART[name]
            path = params[key].path.casefold()
            slot = self.paths.setdefault((name, path), sum(n == name for n, _ in self.paths))
            total = self.counts[name] or 1
            if slot >= total:
                raise ValueError(f"Multiple textures in FH4 sheet slot {name}")
            columns = math.ceil(math.sqrt(total))
            w //= columns
            h //= math.ceil(total / columns)
            x += slot % columns * w
            y += slot // columns * h
            if (x, y) not in self.images:
                src = self.texture(params[key].path)
                im = src.convert("RGBA")
                if key == OPACITY:
                    colour = swatch(self.ns, mat) if heater else None
                    im = Image.new("RGBA", src.size, colour or "white")
                    im.putalpha(src.convert("L"))
                self.images[x, y] = im.resize((w, h), Image.Resampling.LANCZOS)
            uv = np.asarray(model.uvs[0][start : start + count], dtype=float) if samples is None else samples
            return atlas_uv(uv, x, y, w, h)
        rgb = swatch(self.ns, mat)
        if rgb is None:
            self.unresolved.add(name)
            rgb = (255, 255, 255)
        return self.solid(rgb, count)

    def solid(self, rgb, count):
        k = self.cells.setdefault(rgb, len(self.cells))
        if k >= 128:
            raise ValueError("too many source swatches")
        return [((k % 16 + 0.5) / 16, (k // 16 + 56.5) / 64)] * count

    def finish(self):
        self.sheet = Image.new("RGBA", (SIZE, SIZE))
        for pos, im in self.images.items():
            self.sheet.paste(im, pos)
        for rgb, i in self.cells.items():
            x, y = i % 16 * SIZE // 16, (56 + i // 16) * SIZE // 64
            self.sheet.paste((*rgb, 255), (x, y, x + SIZE // 16, y + SIZE // 64))
        self.raw = self.sheet.tobytes()
        print("Unresolved swatches:", sorted(self.unresolved))


def decode(model, mesh, shift=0):
    _, faces, points, normals, start, _ = model.process_mesh(mesh)
    if np.shape(points) != (len(points), 3) or np.shape(normals) != np.shape(points) or not len(points):
        raise ValueError(f"Invalid positions or normals in {mesh.name}")
    if np.shape(faces) != (len(faces), 3) or not len(faces):
        raise ValueError(f"Invalid triangles in {mesh.name}")
    xyz = np.asarray(points, dtype=float)[:, [0, 2, 1]] * (-1, 1, 1)
    nrm = np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1)
    xyz[:, 0] += shift
    indices = np.asarray(faces, dtype=np.int64)
    if not np.isfinite(xyz).all() or not np.isfinite(nrm).all() or indices.min() < 0 or indices.max() >= len(points):
        raise ValueError(mesh.name)
    return xyz, nrm, start, indices.ravel()


def tiled_uv(xyz, normals, indices, uv):
    """Cut each face at whole repeats before putting its UVs in a single atlas cell."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    if np.all((uv >= 0) & (uv <= 1)):
        return xyz, normals, indices, uv
    points, directions, faces, coords = [], [], [], []
    for tri in indices.reshape(-1, 3):
        src = uv[tri]
        polys = [list(zip(np.eye(3), src, strict=True))]
        for axis, values in enumerate(src.T):
            for line in range(math.floor(values.min()) + 1, math.ceil(values.max())):
                polys = [piece for poly in polys for piece in _split_poly(poly, axis, line)]
        for poly in polys:
            weights, samples = map(np.asarray, zip(*poly, strict=True))
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            coords.extend(samples - np.floor(samples.min(axis=0)))
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces), np.asarray(coords)


def heater_bands(mask):
    """Group identical rows into V bands, each with its opaque U intervals."""
    if mask.ndim != 2 or not np.isin(mask, (0, 255)).all():
        raise ValueError("Unsupported heater opacity mask")
    changes = np.flatnonzero(np.any(mask[1:] != mask[:-1], axis=1)) + 1
    for start, end in zip(np.r_[0, changes], np.r_[changes, len(mask)], strict=True):
        row = mask[start] == 255
        if row.any():
            runs = None
            if not row.all():
                edges = np.flatnonzero(np.diff(np.r_[False, row, False]))
                runs = [(a, b, None) for a, b in edges.reshape(-1, 2) / len(row)]
            yield start / len(mask), end / len(mask), runs


def heater_strips(poly, axis, bands):
    """Intersect with each repeated half-open interval, including constant UVs."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    values = [uv[axis] for _, uv in poly]
    low, high = min(values), max(values)
    for offset in range(math.floor(low), math.floor(high) + 1):
        for start, end, runs in bands:
            start, end = start + offset, end + offset
            if (high <= start and low < start) or low >= end:
                continue
            piece = _split_poly(poly, axis, start)[-1] if low < start else poly
            if high > end:
                piece = _split_poly(piece, axis, end)[0]
            if runs is None:
                yield piece
            else:
                yield from heater_strips(piece, 0, runs)


def heater_lines(xyz, normals, indices, uv, mask):
    """Clip a tiled binary mask into geometry, preserving the source triangle winding."""
    bands = list(heater_bands(mask))
    points = []
    directions = []
    faces = []
    basis = np.eye(3)
    for tri in indices.reshape(-1, 3):
        triangle = list(zip(basis, uv[tri], strict=True))
        for poly in heater_strips(triangle, 1, bands):
            weights = np.array([b for b, _ in poly])
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    if not faces:
        return xyz[:0], normals[:0], indices[:0]
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces)


def indicator_faces(xyz, indices):
    """Merged markerL|markerR submeshes share one material. Split at the centre plane."""
    triangles = indices.reshape(-1, 3)
    x = xyz[triangles, 0]
    if ((x.min(axis=1) < 0) & (x.max(axis=1) > 0)).any():
        raise ValueError("Indicator triangle crosses vehicle centre")
    left = x.mean(axis=1) < 0
    for mask, side in ((left, "left"), (~left, "right")):
        if mask.any():
            used, local = np.unique(triangles[mask].ravel(), return_inverse=True)
            yield "indicator_" + side, used, local


# UPVH roles of the canonical PANELS sections above (damage/host.py).
_LID_ROLES = {"hooda": 4, "trunk": 5}


@dataclass
class LidSection(carbin.SubSection):
    """Keep the stock bind and any Forzavista identity through split_exposed."""

    lid_bind: tuple = field(compare=False)
    assembly: str | None = field(compare=False)


def _lid_bind(kind, name, tech, model, mesh):
    """Direct rigid bind only. Bone spelling does not tell us which lid opens (#1161)."""
    kind = kind.casefold()
    if kind not in ("hood", "trunk") or name not in ("body", "hooda", "trunk"):
        return None
    if fm.classify(tech)[1] == fm.LIGHTS or mesh.skinning_elements_count:
        return None
    bones = model.skeleton.bones
    if not 0 <= mesh.bone_index < len(bones):
        return None
    bone = bones[mesh.bone_index]
    key = bone.name.casefold()
    if key not in ("bonehood", "bonetrunk"):
        return None
    return kind, key, tuple(map(tuple, bone.transform))


def lid_accessories(body, sections, lod):
    """Match across emitted exterior LODs, independent of attachment order and host."""
    owners = defaultdict(set)
    for section in body:
        if section.name in _LID_ROLES:
            for sub in section.subsections:
                if isinstance(sub, LidSection):
                    owners[sub.lid_bind[1:]].add(_LID_ROLES[section.name])
    for section in sections:
        if section.name != "body":
            continue
        for sub in section.subsections:
            if sub.lod == lod and isinstance(sub, LidSection):
                kind, bone, transform = sub.lid_bind
                role = _LID_ROLES[PANELS[kind]]
                if owners.get((bone, transform)) == {role}:
                    yield sub, role


def add(
    sections, name, lod, tech, vertices, indices, *, emblem=None, origin=None, dial=None, assembly=None, lid_bind=None
):
    zero = (0.0, 0.0, 0.0)
    sec = sections.setdefault(name, carbin.Section(name, zero, zero, zero))
    pool = sec.lod_vertices if lod else sec.lod0_vertices
    args = tech, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, (indices + len(pool)).tolist()
    if origin is not None:
        sub = fh4_glass.DoorSection(*args, origin)
    elif dial is not None:
        sub = DialSection(*args, tuple(vertices), len(pool), dial)
    elif lid_bind is not None:
        sub = LidSection(*args, lid_bind, assembly)
    elif assembly:
        sub = fh4_forzavista.DrivingSection(*args, assembly)
    else:
        sub = carbin.SubSection(*args) if emblem is None else fh4_emblems.Emblem(*args, emblem)
    pool.extend(vertices)
    sec.subsections.append(sub)


def spindle(name):
    # Wheel model bindings in the older scene variant use hubLF/RF/LR/RR.
    return "spindle" + name[3:] if name.startswith("hub") else name


def _placeholders(lib, scene):
    # On all four three-wheelers a dummy binding supplies a badge only.
    # The real wheel can be on either side. See research/fh4-tyres.md.
    bindings = {spindle(m.bone_name): m for m in scene.part_wheels.models}
    hidden = set()
    for axle in ("F", "R"):
        pair = [bindings["spindle" + side + axle] for side in ("L", "R")]
        if pair[0].path == pair[1].path:
            continue
        for md in pair:
            model = lib.model(lib.read(md.path))
            names = {
                model.materials[m.material_id].name.lower().split("|")[0]
                for m in model.meshes
                if m.render_pass & 16
                and not m.render_pass & 4
                and m.material_id >= 0
                and exterior_lods(m.levels_of_detail & md.levels_of_detail)
            }
            if names and all(name.startswith("wheel_badge") for name in names):
                hidden.add(spindle(md.bone_name))
    if len(hidden) > 1:
        raise ValueError(f"Unsupported placeholder wheel layout: {sorted(hidden)}")
    return hidden


def _axle_binding(hidden, axle):
    left, right = "spindleL" + axle, "spindleR" + axle
    return (right if left in hidden else left), (left in hidden or right in hidden)


def _rotors(scene, bone):
    for md in scene.part_brakes.models if scene.part_brakes is not None else ():
        if spindle(md.bone_name) == bone and "rotor" in md.path.lower():
            yield md


def _wheel_models(lib, scene, source, size, hidden, *, rear, shared=False):
    bone, single = _axle_binding(hidden, "R" if rear else "F")
    width, aspect, rim = size
    wheel = next(m for m in scene.part_wheels.models if spindle(m.bone_name) == bone)
    spindle_x = None
    if wheel.draw_groups & 1:
        model = fh4_paint.apply(lib, wheel, wheel=True)
        # SetWheelAndTireTransforms attaches the rotor to the rim's local
        # spindle before applying the stock track. See research/fh4-tyres.md.
        if not single:
            (spindle_x,) = (b.transform[3][0] for b in model.skeleton.bones if b.name == "spindle")
        model.set_weights(((rim - 10) / 14, (1 - width / 1000) / 0.9), 1)
        yield "Wheels", model, wheel.levels_of_detail, -width / 2000, rear
    # FH4 TireCompound morph basis. The paired LR model already contains
    # both tyres on one spindle, at the combined axle-specific width.
    model = lib.model(source)
    model.set_weights(((width * aspect / 100 - 225 + rim * 12.7) / 275, (rim - 10) / 14, 0, 0, 0), width / 1000)
    yield "TireCompound", model, 127, -width / 2000, rear
    for md in _rotors(scene, bone):
        # The single wheel is centred on the vehicle. Its scene
        # translation is not an outer face. Project the brake offset
        # onto the wheel axis (reversed for the right-side model).
        x = md.transform[3][0]
        if single:
            shift = x * wheel.transform[0][0]
        else:
            offset = spindle_x if spindle_x is not None else x - wheel.transform[3][0]
            shift = offset - width / 2000
        yield "Brakes", lib.model(lib.read(md.path)), md.levels_of_detail, shift, rear
    if shared and spindle_x is not None:
        # A common rim has one local spindle X, but CarScene still binds
        # each rotor independently, including a missing LR rotor.
        for md in _rotors(scene, "spindleLR"):
            yield "Brakes", lib.model(lib.read(md.path)), md.levels_of_detail, spindle_x - width / 2000, True


def tyre_sources(cars, spec, *, hidden=()):
    """Front tyre bytes and an optional rear source requiring independent axle fits."""
    name = spec.tyre_model
    with zipfile.ZipFile(cars / "_library/scene/tires" / f"tire_{name}.zip") as z:
        common = f"tireL_{name}.modelbin"
        if common.casefold() not in {path.casefold() for path in z.namelist()}:
            return z.read(member(z, f"tireLF_{name}.modelbin")), z.read(member(z, f"tireLR_{name}.modelbin"))
        front = z.read(member(z, common))
    # A shared tyre file is a morph basis. Scaling a finished front
    # wheel to the rear tyre would also scale its rim and rotor, even
    # when the rim diameter is unchanged. See research/fh4-tyres.md.
    separate = hidden or tuple(spec.rear_tyre or spec.tyre) != tuple(spec.tyre)
    return front, front if separate else None


def _distinct_rims(scene):
    paths = {
        m.path
        for m in scene.part_wheels.models
        if m.draw_groups & EXTERIOR and spindle(m.bone_name) in ("spindleLF", "spindleLR")
    }
    return len(paths) > 1


def _shared_rim(scene, tyres):
    return tyres[1] is None and not _distinct_rims(scene)


# Stock FH4 licence-plate base slab identifiers across all 761 non-traffic scenes:
# 682 cars use shader retro_licenseplate_base (US_Plate_base / EU_Plate_base), and
# 25 Horizon Edition / special-edition cars use badge_clc_diffusemetallerpch1masknorm
# on the same US_Plate_base / EU_Plate_base slab mesh (707 cars / 709 draws total).
PLATE_BASE_MATERIALS = frozenset({"us_plate_base", "eu_plate_base"})


def _is_plate_base_material(mat) -> bool:
    shader = (getattr(mat.params, "shader_name", None) or "").lower()
    if shader == "retro_licenseplate_base":
        return True
    mat_name = mat.name.lower().split("|")[0]
    return shader == "badge_clc_diffusemetallerpch1masknorm" and mat_name in PLATE_BASE_MATERIALS


def plate_locators(lib, scene) -> list[PlateLocator]:
    """Extract exterior stock Plate base slabs in Forza space without adding them to car.body."""
    locators: list[PlateLocator] = []
    for md in stock(scene):
        if part_type(md.type) != "Plate" or not md.draw_groups & EXTERIOR:
            continue
        if md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        model = lib.model(lib.read(md.path))
        bones = model.skeleton.bones
        for mesh in model.meshes:
            if (
                mesh.material_id < 0
                or not mesh.render_pass & 16
                or 1 not in exterior_lods(mesh.levels_of_detail & md.levels_of_detail)
            ):
                continue
            if not _is_plate_base_material(model.materials[mesh.material_id]):
                continue
            xyz, nrm, _, indices = decode(model, mesh)
            used = np.unique(indices)
            bone = bones[mesh.bone_index].name if 0 <= mesh.bone_index < len(bones) else ""
            locators.append(PlateLocator(xyz[used].copy(), nrm[used].copy(), bone))
    return locators


def models(lib, scene, tyres, spec, *, hidden=()):
    for attachment, md in enumerate(stock(scene)):
        kind = part_type(md.type)
        if not md.draw_groups & (EXTERIOR | COCKPIT) or kind in ("ControlArm", "Plate", "Wheels"):
            continue
        if md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        model = fh4_paint.apply(lib, md)
        model.draw_groups = md.draw_groups
        model.attachment = attachment, md.path
        if kind.casefold() in fh4_backing.PREFIX and md.draw_groups & EXTERIOR:
            model.backing_flags = getattr(md, "paint_flags", {})
        if kind == "InteriorWindows":
            # A nonzero group or a scene override can replace the material.
            for mat in model.materials:
                if getattr(mat, "params", None) and mat.params.shader_name == WINDSCREEN_LIVERY:
                    mat.banner_flags = getattr(md, "paint_flags", {}).get(mat.name)
        yield kind, model, md.levels_of_detail, 0, False
    front, rear = tyres
    shared = _shared_rim(scene, tyres)
    yield from _wheel_models(lib, scene, front, spec.tyre, hidden, rear=False, shared=shared)
    if not shared:
        source = front if rear is None else rear
        yield from _wheel_models(lib, scene, source, spec.rear_tyre or spec.tyre, hidden, rear=True)


def _nominal_tyre(size):
    """Nominal (width, radius) in metres from Data_Car (width_mm, aspect_pct, rim_in).

    Matches ForzaTech showroom 0x8265C5D8..0x8265C628:
    R_nom = 0.0127 * WheelDiameterIN + 0.01 * W_nom * Aspect.
    """
    width, aspect, rim = size
    return width / 1000.0, (rim * 25.4 + 2.0 * width * aspect / 100.0) / 2000.0


def _rake_pose(layout, front_radius, rear_radius):
    """Axle-height pitch pivot (y_pivot, mid_z, theta, wb_eff) for unequal stock ride heights.

    ForzaTech (FH1 0x8265CC8C..0x8265CD70, 0x82BF6904, 0x82D33530) places hubs in body space at
    Y = B_y + R_nom - DefRideHeight and pitches the body along (0, H_f - H_r, WB).
    DSF's ground height 0088F595 (spec+0x48F0 = R_0 - hub_0.y) and static/preview draw 008A7E00
    require level tyre bottoms (Y_bot_f == Y_bot_r), matching 134/140 vanilla four-wheel hosts.
    Pivoting about the axle-height midpoint (0, B_y + (R_f + R_r)/2 - (H_f + H_r)/2, mid_z)
    by theta = atan2(H_r - H_f, WB) keeps tyre bottoms strictly level and bounds hub-to-arch
    residual to <= 0.935 mm longitudinal / <= 0.014 mm vertical across all 759 FH4 stock cars.
    """
    if layout is None or layout.front_ride_height is None or layout.rear_ride_height is None:
        return None
    h_f, h_r = layout.front_ride_height, layout.rear_ride_height
    y_pivot = layout.mid_y + 0.5 * (front_radius + rear_radius) - 0.5 * (h_f + h_r)
    theta = math.atan2(h_r - h_f, layout.wheelbase)
    wb_eff = math.hypot(layout.wheelbase, h_r - h_f)
    return y_pivot, layout.mid_z, theta, wb_eff


def _pitch_point(point, y_pivot, mid_z, c, s):
    x, y, z = point
    dy, dz = y - y_pivot, z - mid_z
    return (x, y_pivot + dy * c + dz * s, mid_z - dy * s + dz * c)


def _pitch_vector(vec, c, s):
    x, y, z = vec
    return (x, y * c + z * s, -y * s + z * c)


def _pitch_sections(sections, y_pivot, mid_z, c, s, seen):
    for sec in sections:
        if id(sec) in seen:
            continue
        seen.add(id(sec))
        for attr in ("lod_vertices", "lod0_vertices"):
            verts = getattr(sec, attr)
            if not verts:
                continue
            setattr(
                sec,
                attr,
                [
                    carbin.Vertex(
                        _pitch_point(v.position, y_pivot, mid_z, c, s),
                        v.uv0,
                        v.uv1,
                        _pitch_vector(v.normal, c, s),
                        v.extra,
                    )
                    for v in verts
                ],
            )
        # Preserve DialSection identity tracking (#1030) against the pitched vertex pool.
        for sub in sec.subsections:
            if isinstance(sub, DialSection):
                pool = sec.lod_vertices if sub.lod else sec.lod0_vertices
                sub.vertices = tuple(pool[sub.offset : sub.offset + len(sub.vertices)])


def _apply_rake_pitch(
    body, cabin, backing, dials, tracks, y_pivot, mid_z, theta, *, door_hinges=None, plate_locators=None
):
    """Rigidly pitch all non-wheel body-frame geometry, gauges, backing, popup tracks, door hinges and plate locators."""
    if abs(theta) <= 1e-6:
        return
    c, s = math.cos(theta), math.sin(theta)
    seen = set()
    _pitch_sections(body, y_pivot, mid_z, c, s, seen)
    _pitch_sections(cabin, y_pivot, mid_z, c, s, seen)
    rot_forza = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]], dtype=float)
    pivot_arr = np.array([0.0, y_pivot, mid_z], dtype=float)
    for item in backing:
        item.positions = (item.positions - pivot_arr) @ rot_forza.T + pivot_arr
        item.normals = item.normals @ rot_forza.T
    if plate_locators:
        for i, loc in enumerate(plate_locators):
            plate_locators[i] = replace(
                loc,
                positions=(loc.positions - pivot_arr) @ rot_forza.T + pivot_arr,
                normals=loc.normals @ rot_forza.T,
            )
    for gauge, _ in dials.values():
        gauge.pivot = _pitch_point(gauge.pivot, y_pivot, mid_z, c, s)
        gauge.normal = _pitch_vector(gauge.normal, c, s)
    if door_hinges:
        for role, hinge in list(door_hinges.items()):
            door_hinges[role] = replace(
                hinge,
                pivot=_pitch_point(hinge.pivot, y_pivot, mid_z, c, s),
                axis=_pitch_vector(hinge.axis, c, s),
            )
    # Popup track keys live in DSF vehicle space (Placement negates x and z), where
    # P_dsf = diag(-1, 1, -1) P_forza diag(-1, 1, -1) maps (x, y, z) -> (x, c*y - s*z, s*y + c*z).
    for name, (hinge, track) in list(tracks.items()):
        new_hinge = _pitch_point(hinge, y_pivot, mid_z, c, s)
        new_trans = tuple(
            panel_animation.Key(k.x, c * k.y - s * k.z, s * k.y + c * k.z, k.time) for k in track.translation
        )
        new_rot = tuple(panel_animation.Key(k.x, c * k.y - s * k.z, s * k.y + c * k.z, k.time) for k in track.rotation)
        tracks[name] = (new_hinge, replace(track, translation=new_trans, rotation=new_rot))


def dimensions(
    scene,
    wheel,
    *,
    layout=None,
    hidden=(),
    tyre_widths=None,
    tyre_radii=None,
    front_drawn_radius=None,
):
    p = {spindle(m.bone_name): m.transform[3] for m in scene.part_wheels.models}
    ends = {"spindleLF", "spindleLR", "spindleRF", "spindleRR"}
    middle = None
    if set(p) == ends | {"spindleLM", "spindleRM"}:
        # Non-front wheels use the rear track in the FH4 presentation transform.
        outer = layout.rear_outer if layout else abs(p["spindleRM"][0] - p["spindleLM"][0])
        mid = layout.middle_z if layout else None
        middle = (outer, mid if mid is not None else -p["spindleLM"][2])
    elif set(p) != ends:
        raise ValueError(f"Unsupported spindle layout: {sorted(p)}")
    front_bone, single_front = _axle_binding(hidden, "F")
    rear_bone, single_rear = _axle_binding(hidden, "R")
    front, rear = p[front_bone], p[rear_bone]
    radius, width = tyre_size(wheel)
    anchor_front = anchor_rear = None
    ride_height = radius - front[1]
    if layout:
        # Stock Model*TrackOuter spans the outside faces. ForzaTech (0x8265CD20)
        # subtracts the nominal Data_Car width once per axle.
        span, rear_span = layout.front_outer, layout.rear_outer
        wheelbase, mid_z = layout.wheelbase, layout.mid_z
        if tyre_widths is not None:
            anchor_front, anchor_rear = tyre_widths
        nom_r_f, nom_r_r = tyre_radii if tyre_radii is not None else (radius, radius)
        rake = _rake_pose(layout, nom_r_f, nom_r_r)
        if rake is not None:
            y_pivot, _, theta, wheelbase = rake
            y_hub_f = y_pivot + 0.5 * (nom_r_f - nom_r_r)
            drawn_front_r = front_drawn_radius if front_drawn_radius is not None else radius
            ride_height = drawn_front_r - y_hub_f
            if middle is not None and abs(theta) > 1e-6:
                y_m = layout.mid_y + nom_r_r - layout.rear_ride_height
                _, _, mid_z_rot = _pitch_point((0.0, y_m, middle[1]), y_pivot, mid_z, math.cos(theta), math.sin(theta))
                middle = (middle[0], mid_z_rot)
            source = "FH4 stock Data_CarBody track, wheelbase and DefRideHeight"
        else:
            source = "FH4 stock Data_CarBody track and wheelbase, scene spindle height"
    else:
        # Partial exports have no stock body. A badge on a three-wheeler
        # cannot locate an outer tyre face. Use the real tyre's own width.
        widths = tyre_widths or (width, width)
        span = widths[0] if single_front else abs(p["spindleRF"][0] - p["spindleLF"][0])
        rear_span = widths[1] if single_rear else abs(p["spindleRR"][0] - p["spindleLR"][0])
        wheelbase, mid_z = front[2] - rear[2], -(front[2] + rear[2]) / 2
        source = "FH4 spindle transforms"
        if single_front or single_rear:
            source += " + single tyre width"
    return CarDims(
        wheelbase,
        mid_z,
        span,
        radius,
        width,
        source,
        ride_height,
        rear_span,
        tyre_centre(wheel),
        middle,
        anchor_front,
        anchor_rear,
    )


class ClipData(gr._Data):
    """FH4 RX-7 writes uncompressed LE64 sections. Reuse the typed curve reader."""

    def __init__(self, blob):
        if len(blob) < 456 or blob[:16] != bytes.fromhex("e59b495e6f631f141e13eba990beedc4"):
            raise ValueError("expected LE64 GR2")
        version, length, crc, table, count, _, _, section, offset, tag = struct.unpack_from("<10I", blob, 32)
        if (
            (version, table, count, section, offset, tag) != (7, 72, 8, 0, 0, 0x80000039)
            or len(blob) != length
            or zlib.crc32(blob[104:]) != crc
        ):
            raise ValueError("unexpected FH4 GR2 header")
        codec, pos, n, size, _, _, _, reloc, num = struct.unpack_from("<9I", blob, 104)
        if codec or n != size or pos + n > length or reloc + num * 12 > length:
            raise ValueError("bad raw GR2 section")
        self.data = blob[pos : pos + n]
        self.links = {}
        for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * num]):
            if src + 8 > size or src in self.links or target not in (0, 6):
                raise ValueError("bad relocation")
            self.links[src] = target, dest


def motion(z, name, bone, *, clips=None):
    data = ClipData(z.read(member(z, "Animations/" + name + ".gr2")))
    (animation,) = data.refs(120)
    duration, _step = data.read(animation + 8, "ff")
    tracks = [b for pos in data.refs(animation + 20) for b in data.array(pos + 20, 60) if data.name(b) == bone]
    (base,) = tracks
    track = gr.Track(*(gr._curve(data, data.ptr(base + off), dim) for off, dim in ((20, 4), (36, 3), (52, 9))))
    if clips is not None:
        clips[bone] = data, track
    return duration, track, data.basis()


def pivot(model, mesh):
    x, y, z, _ = model.skeleton.bones[mesh.bone_index].transform[3]
    return (x, y, -z)


def popups(z, pivots):
    tracks = {}
    for name in sorted(k for k in pivots if k.startswith("headlight")):
        side = name[len("headlight")]
        bone = "boneHeadlight" + name[len("headlight") :]
        seconds, track, basis = motion(z, "headlight" + side + "_open", bone)
        origin = track.matrix(0)
        inv = np.linalg.inv(origin)
        rot = []
        disp = []
        prev_rv = np.zeros(3)
        ticks = round(seconds * active_aero._TICKS)
        if ticks <= 0:
            raise ValueError("Expected a positive headlamp clip duration")
        for i in range(ticks + 1):
            t = i / active_aero._TICKS
            if i == 0:
                zero = panel_animation.Key(0.0, 0.0, 0.0, 0.0)
                disp.append(zero)
                rot.append(zero)
                continue
            pose = track.matrix(seconds * i / ticks)
            # The mesh pivot is the first pose's origin. Convert its Forza-space
            # movement into DSF vehicle space with active_aero._AXES, matching _rotvec.
            movement = active_aero._AXES @ (basis[:3, :3] @ (pose[:3, 3] - origin[:3, 3]))
            matrix = basis @ pose @ inv @ basis
            rv = active_aero._rotvec(matrix)
            if rv is None:
                raise ValueError("lamp rotation")
            rv = active_aero._align_rotvec(prev_rv, rv)
            prev_rv = rv
            disp.append(panel_animation.Key(float(movement[0]), float(movement[1]), float(movement[2]), t))
            rot.append(panel_animation.Key(float(rv[0]), float(rv[1]), float(rv[2]), t))
        tracks[name] = (
            pivots[name],
            panel_animation.Track(panel_animation.POPUP_HEADLAMP, tuple(disp), tuple(rot), active_aero._ZERO_TAIL),
        )
    return tracks


def groups(tracks, _body, place, _donor):
    return tuple(
        active_aero.PanelGroup((name,), place.point(hinge), (track,), owner_role=37, reuse_owner=False)
        for name, (hinge, track) in tracks.items()
    )


def _panel_groups_fn(tracks, aero, rake_pose):
    if not tracks and not (aero and aero.drawn_bones):
        return None
    return lambda body, place, donor: (
        (groups(tracks, body, place, donor) if tracks else ())
        + (fh4_aero.groups(aero, rake_pose, body, place, donor) if aero else ())
    )


def needle_arc(first, last, basis):
    # Rotation in the parent frame is last * conjugate(first). A reflected
    # frame transforms a rotation axis as an axial vector, det(B) B axis.
    first = first / np.linalg.norm(first)
    last = last / np.linalg.norm(last)
    xyz = first[3] * last[:3] - last[3] * first[:3] + np.cross(first[:3], last[:3])
    rotation = basis[:3, :3]
    axis = np.linalg.det(rotation) * rotation @ xyz
    length = np.linalg.norm(axis)
    if not np.isfinite(length) or not length:
        raise ValueError("Invalid dial sweep")
    sweep = math.degrees(2 * math.acos(float(np.clip(first @ last, -1, 1))))
    return tuple((axis / length).tolist()), sweep


def dial_inputs(z, speed_kmh, tach_rpm, *, clips=None):
    """Resolve scale and clip before separating a needle from the static cabin."""
    scales = fh4_gsf.read_archive(z) if speed_kmh is None or tach_rpm is None else {}
    inputs = {}
    for family, limit in (("speed", speed_kmh / 1.609344 if speed_kmh else None), ("tach", tach_rpm)):
        if limit is None and family not in scales:
            continue
        try:
            _, track, basis = motion(z, family + "ometer", "bone" + family.title(), clips=clips)
            first, last = track.orientation.controls[[0, -1]]
            axis, sweep = needle_arc(first, last, basis)
        except (ValueError, IndexError, KeyError, struct.error):
            if limit is not None:
                raise
            continue
        source = "FH4 GR2 sweep and printed dial endpoints"
        if limit is None:
            limit = fh4_gsf.dial_limit(scales[family], family, sweep)
            source = "FH4 GR2 sweep and GSF linear equation"
        if limit is not None:
            inputs[family] = (axis, sweep, limit, source)
    return inputs


def dial_bindings(parts, inputs):
    """Only separate a complete needle with one pivot and a matching animated bone."""
    pivots = {}
    if not inputs:
        return pivots
    invalid = set()
    for kind, model, mask, _shift, _rear in parts:
        if kind not in ("Dash", "Gauges") or not model.draw_groups & COCKPIT:
            continue
        for mesh in model.meshes:
            if (
                mesh.material_id < 0
                or not mesh.render_pass & 16
                or 1 not in exterior_lods(mesh.levels_of_detail & mask)
            ):
                continue
            part = mesh.name.split("_")[0].lower()
            bones = model.skeleton.bones
            if not 0 <= mesh.bone_index < len(bones):
                invalid.add(part)
                continue
            bone = bones[mesh.bone_index].name
            for family in inputs:
                expected = "bone" + family.title()
                if part != family and bone != expected:
                    continue
                if (
                    kind != "Dash"
                    or part != family
                    or bone != expected
                    or not role(kind, part, model.materials[mesh.material_id])
                ):
                    invalid.add(family)
                    continue
                pos = pivot(model, mesh)
                if pivots.setdefault(family, pos) != pos:
                    invalid.add(family)
    return {key: pos for key, pos in pivots.items() if key not in invalid}


def gauges(inputs, pivots, cabin):
    for family, (axis, sweep, limit, source) in inputs.items():
        name = family + "_min"
        if family not in pivots or name not in cabin:
            continue
        g = instruments.Gauge(family, pivots[family], axis, sweep, cabin[name])
        cal = instruments.calibrate_gauge(g, None, limit)
        cal.source = source
        yield family, (g, cal)


def section_for_mesh(kind, part, model, mesh, pivots, *, articulated):
    if part == "steering" and model.skeleton.bones[mesh.bone_index].name == "boneSteeringWheelSpindle":
        return "steering_wheel"
    if kind == "PrimaryLights":
        bone = model.skeleton.bones[mesh.bone_index].name
        if bone.split("_")[0] in ("boneHeadlightL", "boneHeadlightR"):
            name = "headlight" + bone[len("boneHeadlight") :]
            if articulated:
                hinge = pivot(model, mesh)
                if pivots.setdefault(name, hinge) != hinge:
                    raise ValueError(f"Conflicting {bone} pivots")
            return name
        if articulated and section_name(kind, part) in ("headlightL", "headlightR"):
            return "body"
    return section_name(kind, part)


def heater_geometry(xyz, normals, indices, uv, mask, tiling, *, cutout=False):
    """Clip binary wires, or return UVs for the two-dimensional atlas."""
    # Undo the reader's V flip before the shader's UV0 * tiling.
    # Only ch1_alphablend has existing unit-scale atlas artwork.
    scaled = tuple(tiling) != (1, 1)
    binary = mask.ndim == 2 and np.isin(mask, (0, 255)).all()
    clip = cutout or (binary and (scaled or np.all(mask == mask[:, :1])))
    if scaled or clip:
        uv = np.array(uv, dtype=float)
        uv[:, 1] = 1 - uv[:, 1]
        uv *= tiling
        if clip:
            # Clip in source space. Atlas edges clamp and the cabin badge
            # material fills transparent gaps (research/fh4-glass.md).
            return (*heater_lines(xyz, normals, indices, uv, mask), None)
        uv[:, 1] = 1 - uv[:, 1]
    return tiled_uv(xyz, normals, indices, np.asarray(uv, dtype=float))


def mesh_data(model, mesh, mat, part, shift, sheets, *, lamp_lens=False, chrome=False, decoded=None):
    xyz, nrm, start, indices = decoded if decoded is not None else decode(model, mesh, shift)
    opacity = mat.params.parameters.get(OPACITY)
    heater = False
    samples = None
    mask = lamp_lens and masked_lens(mat)
    cutout = cutout_heater(part, mesh, mat)
    if cutout or heater_mask(part, mat):
        xyz, nrm, indices, samples = heater_geometry(
            xyz,
            nrm,
            indices,
            model.uvs[0][start : start + len(xyz)],
            np.asarray(sheets.texture(opacity.path)),
            mat.params.parameters[HEATER_TILING].value,
            cutout=cutout,
        )
        heater = samples is not None
    elif mask or (mat.name.lower().split("|")[0] == "rivet_003" and opacity):
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        if mask:
            source = source * mat.params.parameters[LENS_TILING].value
        if mask and lens_key(mat.params.parameters) in sheets.wrapped_lenses:
            samples = source
        else:
            xyz, nrm, indices, samples = tiled_uv(xyz, nrm, indices, source)
    badge = heater
    if chrome:
        # Cockpit exterior chrome routes to GLOBAL_LOD_Chrome (CHROME_UV); keep UVs in
        # [0, 1]^2 without allocating an unused white swatch or flagging unresolved.
        uv = [(0.5, 0.5)] * len(xyz)
    elif mat.params.shader_name == "int_ch1_normdiffuseopacity" and (pattern := sheets.shift_patterns.get(id(mesh))):
        window, pos = pattern
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        uv = [tuple(p) for p in (window.pixels(source) + pos) / SIZE]
        badge = True
    elif mat.params.shader_name == WINDSCREEN_LIVERY and opaque_banner(mat):
        stored = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        colour = banner_colour(sheets, mat.params.parameters, stored[indices])
        if colour is None:
            return xyz[:0], [], indices[:0], False
        uv = sheets.solid(colour, len(xyz))
    else:
        uv = sheets.uv(mat, model, start, len(xyz), samples=samples, heater=heater, lamp_lens=lamp_lens)
    uv1 = uv
    if (emblem := getattr(mat, "wheel_emblem", None)) is not None:
        # process_mesh applied the mesh transform and flipped V. The CH2
        # vertex shader reads TEXCOORD1, then its PS scales the unflipped UV.
        channel, (sx, sy) = (1, emblem.tiling) if isinstance(emblem, fh4_emblems.Badge) else (0, (1, 1))
        uv1 = [(u * sx, (1 - v) * sy) for u, v in model.uvs[channel][start : start + len(xyz)]]
    vertices = [
        carbin.Vertex(tuple(p), u, v, tuple(n)) for p, n, u, v in zip(xyz.tolist(), nrm.tolist(), uv, uv1, strict=True)
    ]
    return xyz, vertices, indices, badge


def detached_dash(xyz, indices, hubs):
    # A cabin component beyond both the wheelbase AND the outer track cannot
    # belong to the dashboard. All 783 scenes surveyed in research/fh4-import.md.
    points = xyz[np.asarray(indices)]
    lo, hi = points.min(axis=0), points.max(axis=0)
    return all(hi[i] < min(h[i] for h in hubs) or lo[i] > max(h[i] for h in hubs) for i in (0, 2))


def _window_panels(parts, panes, archive, door_panes, door_bones=None):
    bindings = {}
    panels = insert_panels(parts, panes)
    inserts = fh4_glass.front_inserts(parts, panes)
    panels.update({part: DRIVER_PANELS[part] + "_fh4" for part in inserts})
    # Leave ordinary sections intact. The host may hold a source door shut.
    if door_panes is not None:
        candidates = fh4_glass.door_panes(parts, panes, archive, bindings=bindings) - panels.keys()
        door_panes.update(DRIVER_PANELS[p] for p in candidates)
        bindings = dict(bindings[p] for p in candidates)
    if door_bones is not None:
        bindings = fh4_doors.door_bindings(parts, panes, archive, known=bindings)
        door_bones.update(bindings)
    return panels, inserts, bindings


class _DriverMeshes:
    def __init__(self, cabin):
        self.cabin = cabin
        self.pods = []
        self.clusters = []

    def add(self, section, material, model, mesh, vertices, indices, *, origin=None, dial=None):
        if section == "glassgaugepod_fh4":
            self.pods.append(GaugeCover.read(model, mesh, vertices, indices))
            return
        add(self.cabin, section, 0, material, vertices, indices, origin=origin, dial=dial)
        if section == "glassgaugecluster_fh4":
            self.clusters.append(GaugeCover.read(model, mesh, vertices, indices))

    def finish(self):
        # Dash can precede Gauges. Only an emitted driver cover can replace
        # a duplicate pod. Both exterior draws keep their original materials.
        for pod in self.pods:
            if not any(pod.duplicates(cluster) for cluster in self.clusters):
                add(self.cabin, "glassgaugepod_fh4", 0, "glass", pod.vertices, pod.indices)


def _fork_rear_wheel(sections, *, shared, kind):
    if shared and kind == "Brakes" and "rear_wheel" not in sections:
        # The common rim and tyre precede both rotors. Fork their
        # lists before the first brake, even if only LF is present.
        wheel = sections["wheel"]
        sections["rear_wheel"] = replace(
            wheel,
            lod_vertices=wheel.lod_vertices.copy(),
            lod0_vertices=wheel.lod0_vertices.copy(),
            subsections=wheel.subsections.copy(),
        )


def _door_origin(bindings, door_bones, kind, model, mesh, part, mat, *, dial=None):
    if dial is not None:
        return None
    if door_bones is not None:
        return fh4_doors.door_origin(bindings, kind, model, mesh, part, mat)
    return fh4_glass.door_origin(bindings, kind, model, mesh, part, mat)


def _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones):
    for kind, part, mat, name, tech, model, mesh, shift in deferred_cockpit:
        xyz, vertices, indices, badge = mesh_data(model, mesh, mat, part, shift, sheets, chrome=tech == "chrome")
        if not len(indices) or (kind == "Dash" and detached_dash(xyz, indices, hubs)):
            continue
        origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat)
        section, material = driver_binding(
            kind, part, mat, name, "cockpit_badge" if badge else tech, render_pass=mesh.render_pass
        )
        driver_meshes.add(section, material, model, mesh, vertices, indices, origin=origin)


def read_parts(
    lib,
    scene,
    tyres,
    spec,
    sheets,
    sections,
    cabin,
    pivots,
    *,
    has_clips,
    hidden,
    inputs,
    backing=None,
    archive=None,
    door_panes=None,
    door_bones=None,
    forzavista=None,
    aero=None,
):
    displays = []
    driver_meshes = _DriverMeshes(cabin)
    deferred_cockpit = []
    backing = [] if backing is None else backing
    hubs = [(m.transform[3][0], 0, -m.transform[3][2]) for m in scene.part_wheels.models]
    parts = list(models(lib, scene, tyres, spec, hidden=hidden))
    fh4_forzavista.collect(lib, parts, forzavista)
    panes = inner_panes(parts)
    panels, inserts, bindings = _window_panels(parts, panes, archive, door_panes, door_bones)
    pivots.update(dial_bindings(parts, inputs))
    sheets.plan(parts, panes)
    shared = _shared_rim(scene, tyres)
    parts.reverse()
    while parts:
        kind, model, mask, shift, rear = parts.pop()
        assembly = fh4_forzavista.model_assembly(model)
        backing_section = PANELS[kind.casefold()] if kind in fh4_backing.BUMPER_ROLES else "body"
        first = len(getattr(sections.get(backing_section), "subsections", ()))
        _fork_rear_wheel(sections, shared=shared, kind=kind)
        for mesh, part, mat, lods, driver in selected_meshes(kind, model, mask, panes):
            name = "rear_wheel" if rear else section_for_mesh(kind, part, model, mesh, pivots, articulated=has_clips)
            tech, lods, deferred = _mesh_role(kind, part, mesh, mat, lods, driver, inserts, sheets)
            if panels and kind in ("Windows", "InteriorWindows") and tech == "window":
                name = panels.get(pane_position(part, mat.params.shader_name), name)
            if not tech or tech.startswith("blur"):
                continue
            if deferred:
                # Emit after exterior draws so exterior swatch cell indices stay byte-identical.
                deferred_cockpit.append((kind, part, mat, name, tech, model, mesh, shift))
                continue
            # Save UV0 before the sheet maps it to a generic interior swatch.
            digital = (
                driver
                and kind == "Gauges"
                and mat.params.shader_name.lower() in ("digitalgauge", "digitalgauge_clearcoat")
            )
            face = sheets.private_gauge
            private = (
                face is not None
                and mesh is face.mesh
                and driver
                and kind == "Gauges"
                and tech == "interior"
                and lods == [1]
            )
            decoded = decode(model, mesh, shift) if digital or private else None
            xyz, vertices, indices, badge = mesh_data(
                model, mesh, mat, part, shift, sheets, lamp_lens=tech == "detail_glass_fh4", decoded=decoded
            )
            if not len(indices) or (kind == "Dash" and detached_dash(xyz, indices, hubs)):
                continue
            if badge:
                tech = "cockpit_badge"
            dial = (
                face.vertex_uv(mesh, model.uvs[0][decoded[2] : decoded[2] + len(xyz)], indices)
                if private and indices is decoded[3] and len(xyz) == len(decoded[0])
                else None
            )
            origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat, dial=dial)
            ext_name = (
                fh4_aero.section_for_bone(aero, model, mesh) or name
                if lods and not rear and kind not in ("Wheels", "TireCompound", "Brakes")
                else name
            )
            if tech.startswith("indicator_") and "|" in mesh.name:
                for side, used, local in indicator_faces(xyz, indices):
                    subset = [vertices[i] for i in used]
                    for lod in lods:
                        add(sections, ext_name, lod, side, subset, local, origin=origin)
                continue
            lid_bind = _lid_bind(kind, ext_name, tech, model, mesh) if lods else None
            for lod in lods:
                add(
                    sections,
                    ext_name,
                    lod,
                    tech,
                    vertices,
                    indices,
                    emblem=getattr(mat, "wheel_emblem", None),
                    assembly=assembly,
                    lid_bind=lid_bind,
                    origin=origin,
                    dial=dial,
                )
            if driver and kind == "Dash" and part in inputs and part in pivots:
                add(cabin, part + "_min", 0, tech, vertices, indices)
                continue
            if driver:
                section, material = driver_binding(
                    kind, part, mat, name, tech, render_pass=mesh.render_pass, source=(model, mesh)
                )
                driver_meshes.add(section, material, model, mesh, vertices, indices, origin=origin, dial=dial)
                if digital:
                    start = decoded[2]
                    uv = np.asarray(model.uvs[0][start : start + len(xyz)])
                    displays.append((section, cabin[section].subsections[-1], uv, indices))
        backing.extend(fh4_backing.collect(kind, model, mask, sections.get(backing_section), first))
    _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones)
    driver_meshes.finish()
    return displays


def _rotor_draws(wheel, common, centre):
    from dsfforza.convert.forza2dsf.vertices import RIGID, encode_vertices_batch

    result = defaultdict(Counter)
    brakes = wheel.subsections[common:]
    if not brakes:
        return result
    # Same measured tyre on both axles, so wheel_point has unit scale.
    # Compare DSF's actual position and normal encoding, before baking
    # axle-specific sky. FH4 solid UVs are exact half floats on one sheet.
    start = min(min(sub.indices) for sub in brakes)
    p, n, uv, *_ = carbin.pool_arrays(wheel.lod_vertices)
    pos = (p[start:] - centre) * (-1, 1, -1)
    normal = n[start:] * (-1, 1, -1)
    # Use the compact encoding of the undamaged attributes shared by
    # all three strides. The rotor's actual material can use 28 or 32.
    stride = 20
    data = encode_vertices_batch(stride, pos, uv[start:], None, normal, [RIGID] * len(pos), np.zeros(len(pos)))
    corners = np.frombuffer(data, dtype=f"V{stride}").tolist()
    for sub in brakes:
        for indices in sub.triangles():
            a, b, c = (corners[i - start] for i in indices)
            result[sub.lod][sub.material, min((a, b, c), (b, c, a), (c, a, b))] += 1
    return result


def _rotor_lods(front, rear):
    """Changed draws after the shared rim and tyre. Keep winding and triangle multiplicity."""

    # The shared lists contain the same subsection objects up to the first brake.
    common = 0
    for left, right in zip(front.subsections, rear.subsections, strict=False):
        if left is not right:
            break
        common += 1

    centre = tyre_centre([front])
    a, b = (_rotor_draws(wheel, common, centre) for wheel in (front, rear))
    return {lod for lod in a.keys() | b.keys() if a[lod] != b[lod]}


def _bind_rear(inputs, spec, front, rear, *, separate_tyres, shared):
    rear.name = "wheel"
    if shared:
        inputs.rear_wheel_lods = _rotor_lods(front, rear)
        if not inputs.rear_wheel_lods:
            return
    elif not separate_tyres and rear == front:
        # Different CarScene paths can decode to identical sections (C-Type, MG TA).
        return
    inputs.rear_wheel = [rear]
    # A rim or rotor change alone keeps the shared tyre's measured fit.
    if separate_tyres:
        inputs.tyres = {}
        for axle, (width, aspect, rim) in (("front", spec.tyre), ("rear", spec.rear_tyre or spec.tyre)):
            # Same Data_Car units and shared rear-part split as wheels.axle_tyres.
            inputs.tyres[axle] = ((rim * 25.4 + 2 * width * aspect / 100) / 1000, width / 1000)


def read_car(cars, folder, spec, *, layout=None, database=None):
    from dsfforza.convert import fh4_spinners

    ns = reader()
    sheets = Sheets(ns)
    sections = {}
    cabin = {}
    pivots = {}
    with contextlib.ExitStack() as stack:
        z = stack.enter_context(zipfile.ZipFile(cars / (spec.media + ".zip")))
        scene = scene_file(ns, z, spec.media)
        if scene.ordinal != spec.ordinal:
            raise ValueError("FH4 ordinal disagrees with specifications")
        mfr_data = z.read(member(z, "ManufacturerColors.bin"))
        colours = palette(mfr_data)
        has_clips = any(
            n.lower() in ("animations/headlightl_open.gr2", "animations/headlightr_open.gr2") for n in z.namelist()
        )
        lib = Library(stack, cars, z, ns, spec.media)
        hidden = _placeholders(lib, scene)
        tyres = tyre_sources(cars, spec, hidden=hidden)
        clips = {}
        inputs = dial_inputs(z, spec.speed_kmh, spec.tach_rpm, clips=clips)
        backing = []
        forzavista = []
        door_panes = set()
        door_bones = set()
        aero = fh4_aero.prepare(z)
        displays = read_parts(
            lib,
            scene,
            tyres,
            spec,
            sheets,
            sections,
            cabin,
            pivots,
            has_clips=has_clips,
            hidden=hidden,
            inputs=inputs,
            backing=backing,
            archive=z,
            door_panes=door_panes,
            door_bones=door_bones,
            forzavista=forzavista,
            aero=aero,
        )
        door_hinges = fh4_doors.door_hinges(z, door_bones)
        right_spinners = fh4_spinners.read(lib, scene, spec, sections, hidden)
        locators = plate_locators(lib, scene)

        def _tc(name: str, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
            sec = sections.get(name)
            if sec is None or not any(sub.material == "tire" and sub.indices for sub in sec.subsections):
                return fallback
            return tyre_centre([sec])

        front_tc = _tc("wheel", (0.0, 0.0, 0.0))
        rear_tc = _tc("rear_wheel", front_tc)
        scene_calipers = fh4_calipers.read(
            lib,
            scene,
            spec,
            hidden=hidden,
            mfr_data=mfr_data,
            front_tyre_centre=front_tc,
            rear_tyre_centre=rear_tc,
            database=database,
        )
        panel = fh4_gauges.find(ns, z, spec.media, displays)
        tracks = popups(z, pivots) if has_clips else {}
        inputs, pivots, cabin = fh4_needles.corrected_dials(
            z, inputs, pivots, cabin, clips, speed_kmh=spec.speed_kmh, tach_rpm=spec.tach_rpm
        )
        dials = dict(gauges(inputs, pivots, cabin))
    missing = {"body", "interior", "steering_wheel", "wheel"} - sections.keys()
    if missing:
        raise ValueError(f"Missing stock sections: {sorted(missing)}")
    sheets.finish()
    wheel = [sections.pop("wheel")]
    rear = sections.pop("rear_wheel", None)
    body = list(sections.values())
    w_f, r_f = _nominal_tyre(spec.tyre)
    w_r, r_r = _nominal_tyre(spec.rear_tyre or spec.tyre)
    cabin_list = list(cabin.values())
    rake = _rake_pose(layout, r_f, r_r)
    rake_pose = None
    if rake is not None and abs(rake[2]) > 1e-6:
        _apply_rake_pitch(
            body,
            cabin_list,
            [*backing, *forzavista],
            dials,
            tracks,
            rake[0],
            rake[1],
            rake[2],
            door_hinges=door_hinges,
            plate_locators=locators,
        )
        rake_pose = (rake[0], rake[1], rake[2])
    inputs = SceneInputs(
        cabin_list,
        dials,
        colours,
        _panel_groups_fn(tracks, aero, rake_pose),
        digital_panel=panel,
        exterior_backing=backing,
        forzavista=forzavista,
        door_panes=frozenset(door_panes),
        door_bones=frozenset(door_bones),
        door_hinges=door_hinges,
        right_spinners=right_spinners,
        rake_pose=rake_pose,
        plate_locators=tuple(locators),
        calipers=scene_calipers,
    )
    separate_tyres = tyres[1] is not None
    if rear is not None:
        _bind_rear(inputs, spec, wheel[0], rear, separate_tyres=separate_tyres, shared=_shared_rim(scene, tyres))
    car = ForzaCar(spec.media, folder, body + wheel, body, wheel, scene=inputs)
    front_drawn_radius = inputs.tyres["front"][0] / 2 if inputs.tyres else None
    dims = dimensions(
        scene,
        wheel,
        layout=layout,
        hidden=hidden,
        tyre_widths=(w_f, w_r),
        tyre_radii=(r_f, r_r),
        front_drawn_radius=front_drawn_radius,
    )
    return car, dims, sheets, tracks
