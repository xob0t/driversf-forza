"""Wheel material roles and shared tyre atlas swatches."""

from __future__ import annotations

from dsfforza.convert.dsf_common import SPOKE_DISC, TYRE, WHEEL_BLUR_SHARED

# --- wheels ------------------------------------------------------------------------
#
# The Forza wheel section is one wheel in its own frame: hub at the origin, spin axis x,
# tyre centred on x = 0, and the rim face (spokes, lug nuts, centre cap, blur discs) at -x,
# which is the car's left in Forza space. DSF wheel models face +x: the UPVH wheel table gives
# the +x wheels the identity and the -x wheels a 180-degree turn about y ((0, 1, 0, 0)), so one
# model serves both sides (vanilla 227 and 266: centre cap and spoke disc at x +0.05..+0.12). The
# Forza wheel is turned 180 degrees about y like the body (Placement), which puts the face at +x
# (unturned, all four wheels would show the back of the rim outwards). Vanilla wheels use the shared tyre texture (GLOBAL_Tyre, 512x512 DXT1: red is the grey
# level, green the gloss, blue 255), never Forza's tiling tyre/rim UVs; the tyre is unwrapped onto
# the texture's tread strip and sidewall ring like vanilla tyres (TyreMap; the "tyre" swatch is only
# the fallback). Forza's rims sample the car's own wheel.xds (media/wheels/<car>, port_car.
# extract_wheel): with textures, rims go through the car's atlas on the Chassis material
# (wheel_material, dsf_materials.Texturing.plan(wheels=...)). Without the texture each rim
# material gets a uniform swatch of the tyre texture: the Desanne's rim grey, a dark inner-rim
# grey, bright chrome (research/wheels.md); every rim came out plain silver that way.
# The brake rotor (brake_rotor_section) draws on the shared tyre material (GLOBAL_Tyre,
# 00122b7bf7fa1227, stride 20). Forza's stock <car>_rotor*_LOD0.carbin meshes bind the car's own
# nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c; Xenos piecewise-linear gamma fetch sign_xyz=3,
# research/forza-lenses-re.md) and rewrite drawn subsections to the `rotor` technique in races
# (FH1 0x82da0514, FM4 0x828f9cb0; PS FH1 0xe10c8 / FM4 0x41178: diffuse PWL(tex.rgb) * PaintScale,
# Phong specular, zero cubemap reflection). Each rotor UV chart's area-weighted Forza linear
# luminance and derived specular flux are matched to the closest DXT1-RGB565-uniform 4-mip swatch
# of vanilla GLOBAL_Tyre (all 68 distinct RG pairs in ROTOR_TYRE_SWATCHES, measured directly from
# 00122b7bf7fa1227). Without nodamage_LOD0.xds (untextured builds, unmapped traffic boxes), fallback
# swatches come from Xenos-decoded shared/rotor0.xds (FH1 0x82da29d0, FM4 0x828fbe64) steel ring
# and hub centre: FH1 PaintScale 0.6 -> R 128 / G 240 and R 21 / G 0 (ROTOR_DISC / ROTOR_HUB);
# FM4 PaintScale 1.0 -> R 161 / G 38 and R 28 / G 4.
ROTOR_DISC = "dsf_rotor_disc"  # FH1 fallback disc swatch (shared/rotor0.xds steel ring, R 128, G 240)
ROTOR_HUB = "dsf_rotor_hub"  # FH1 fallback hub swatch (shared/rotor0.xds centre, R 21, G 0)
_ROTOR_DISC_FM4 = "dsf_rotor_r161_g38"  # FM4 fallback disc swatch (shared/rotor0.xds steel ring)
_ROTOR_HUB_FM4 = "dsf_rotor_r28_g4"  # FM4 fallback hub swatch (shared/rotor0.xds centre)
# All 68 distinct (R, G) DXT1-RGB565-uniform 4-mip swatches measured from vanilla GLOBAL_Tyre
# (SSIC 00122b7bf7fa1227, 512x512 DXT1, 4 mips): aligned 8x8 mip0 blocks (one mip3 texel) whose
# total min-to-max spread across all 4 mips stays within one DXT1 RGB565 quantization step
# (R <= 255/31, G <= 255/63), picking the block with smallest normalized RGB565 spread per distinct
# centre RG (texel-centre UVs): (role_name, (u, v), red_srgb, green_srgb).
ROTOR_TYRE_SWATCHES: tuple[tuple[str, tuple[float, float], int, int], ...] = (
    ("dsf_rotor_r21_g0", (0.008789, 0.696289), 21, 0),
    ("dsf_rotor_r26_g1", (0.133789, 0.993164), 26, 1),
    ("dsf_rotor_r26_g2", (0.165039, 0.446289), 26, 2),
    ("dsf_rotor_r26_g4", (0.821289, 0.415039), 26, 4),
    ("dsf_rotor_r26_g5", (0.618164, 0.196289), 26, 5),
    ("dsf_rotor_r28_g2", (0.165039, 0.415039), 28, 2),
    ("dsf_rotor_r28_g4", (0.274414, 0.258789), 28, 4),
    ("dsf_rotor_r29_g1", (0.852539, 0.852539), 29, 1),
    ("dsf_rotor_r29_g2", (0.290039, 0.227539), 29, 2),
    ("dsf_rotor_r29_g4", (0.227539, 0.305664), 29, 4),
    ("dsf_rotor_r29_g5", (0.555664, 0.180664), 29, 5),
    ("dsf_rotor_r29_g10", (0.915039, 0.602539), 29, 10),
    ("dsf_rotor_r32_g1", (0.243164, 0.758789), 32, 1),
    ("dsf_rotor_r32_g2", (0.227539, 0.774414), 32, 2),
    ("dsf_rotor_r32_g4", (0.727539, 0.258789), 32, 4),
    ("dsf_rotor_r32_g5", (0.446289, 0.180664), 32, 5),
    ("dsf_rotor_r35_g1", (0.508789, 0.133789), 35, 1),
    ("dsf_rotor_r35_g2", (0.211914, 0.805664), 35, 2),
    ("dsf_rotor_r35_g5", (0.180664, 0.946289), 35, 5),
    ("dsf_rotor_r36_g2", (0.227539, 0.727539), 36, 2),
    ("dsf_rotor_r37_g1", (0.165039, 0.290039), 37, 1),
    ("dsf_rotor_r37_g2", (0.102539, 0.477539), 37, 2),
    ("dsf_rotor_r38_g1", (0.227539, 0.258789), 38, 1),
    ("dsf_rotor_r38_g2", (0.868164, 0.477539), 38, 2),
    ("dsf_rotor_r40_g2", (0.758789, 0.196289), 40, 2),
    ("dsf_rotor_r41_g2", (0.883789, 0.383789), 41, 2),
    ("dsf_rotor_r41_g4", (0.086914, 0.946289), 41, 4),
    ("dsf_rotor_r43_g1", (0.477539, 0.899414), 43, 1),
    ("dsf_rotor_r43_g2", (0.602539, 0.118164), 43, 2),
    ("dsf_rotor_r43_g4", (0.118164, 0.774414), 43, 4),
    ("dsf_rotor_r45_g2", (0.196289, 0.243164), 45, 2),
    ("dsf_rotor_r45_g4", (0.836914, 0.649414), 45, 4),
    ("dsf_rotor_r46_g2", (0.243164, 0.086914), 46, 2),
    ("dsf_rotor_r46_g4", (0.461914, 0.524414), 46, 4),
    ("dsf_rotor_r46_g5", (0.040039, 0.977539), 46, 5),
    ("dsf_rotor_r49_g2", (0.211914, 0.118164), 49, 2),
    ("dsf_rotor_r49_g4", (0.071289, 0.930664), 49, 4),
    ("dsf_rotor_r49_g5", (0.102539, 0.836914), 49, 5),
    ("dsf_rotor_r51_g2", (0.430664, 0.930664), 51, 2),
    ("dsf_rotor_r51_g4", (0.961914, 0.415039), 51, 4),
    ("dsf_rotor_r51_g5", (0.321289, 0.602539), 51, 5),
    ("dsf_rotor_r53_g4", (0.305664, 0.977539), 53, 4),
    ("dsf_rotor_r54_g4", (0.040039, 0.415039), 54, 4),
    ("dsf_rotor_r54_g5", (0.415039, 0.071289), 54, 5),
    ("dsf_rotor_r57_g4", (0.946289, 0.477539), 57, 4),
    ("dsf_rotor_r59_g5", (0.055664, 0.415039), 59, 5),
    ("dsf_rotor_r59_g6", (0.821289, 0.211914), 59, 6),
    ("dsf_rotor_r61_g6", (0.118164, 0.274414), 61, 6),
    ("dsf_rotor_r62_g4", (0.493164, 0.055664), 62, 4),
    ("dsf_rotor_r62_g5", (0.633789, 0.071289), 62, 5),
    ("dsf_rotor_r62_g6", (0.243164, 0.133789), 62, 6),
    ("dsf_rotor_r65_g4", (0.446289, 0.055664), 65, 4),
    ("dsf_rotor_r65_g6", (0.899414, 0.290039), 65, 6),
    ("dsf_rotor_r65_g8", (0.290039, 0.102539), 65, 8),
    ("dsf_rotor_r68_g6", (0.868164, 0.243164), 68, 6),
    ("dsf_rotor_r90_g42", (0.165039, 0.602539), 90, 42),
    ("dsf_rotor_r98_g53", (0.165039, 0.555664), 98, 53),
    ("dsf_rotor_r102_g56", (0.149414, 0.540039), 102, 56),
    ("dsf_rotor_r106_g58", (0.008789, 0.571289), 106, 58),
    ("dsf_rotor_r115_g26", (0.352539, 0.399414), 115, 26),
    ("dsf_rotor_r119_g28", (0.461914, 0.321289), 119, 28),
    ("dsf_rotor_r128_g240", (0.993164, 0.024414), 128, 240),
    ("dsf_rotor_r131_g190", (0.899414, 0.008789), 131, 190),
    ("dsf_rotor_r131_g240", (0.993164, 0.008789), 131, 240),
    ("dsf_rotor_r156_g36", (0.446289, 0.274414), 156, 36),
    ("dsf_rotor_r158_g37", (0.274414, 0.430664), 158, 37),
    ("dsf_rotor_r161_g38", (0.290039, 0.368164), 161, 38),
    ("dsf_rotor_r164_g38", (0.368164, 0.274414), 164, 38),
)
WHEEL_UV = {
    "tyre": (0.5, 0.0078),
    "rim": (0.906, 0.0078),
    "inner": (0.4375, 0.0547),
    "chrome": (0.117, 0.0078),
    ROTOR_DISC: (0.993164, 0.024414),
    ROTOR_HUB: (0.008789, 0.696289),
    **{name: uv for name, uv, _, _ in ROTOR_TYRE_SWATCHES},
}


def wheel_role(material: str) -> str | None:
    """Which tyre-texture swatch a Forza wheel subsection gets; None = leave out (blur discs,
    shadows, alpha-cut emblems)."""
    if material.startswith("dsf_rotor_") and material in WHEEL_UV:
        return material
    n = material.lower()
    if "blur" in n or "shadow" in n or "emblem" in n or n.startswith("ghost"):
        return None
    if n.startswith(("tire", "tyre", "tread", "sidewall")):
        return "tyre"
    if "inner" in n:
        return "inner"
    if "chrome" in n:
        return "chrome"
    return "rim"


def wheel_material(textures, section, sub, shared: dict) -> bytes | None:
    """DSF material of a Forza wheel subsection; None = leave it out. With the car's
    wheel texture in the atlas (dsf_materials.Texturing.plan(wheels=...)), rims,
    caps and wheel emblems use the entry's Chassis material and their own
    artwork, as vanilla centre caps do (the wheel parts of 110 of the 140 four-wheeled
    vanilla vehicles mix GLOBAL_Tyre with 4 to 244 triangles on the vehicle's own
    Chassis material, in both entries); the tyre stays on the shared tyre material
    (stride 20, like vanilla wheels). Without it, every part is on the shared tyre
    with a uniform swatch per wheel_role (WHEEL_UV)."""
    tyre = shared.get("tyre") or TYRE
    if is_rotor(sub):  # brake_rotor_section: swatches on the tyre material, never the atlas
        return tyre
    if textures is not None:
        from dsfforza.convert import dsf_materials

        if id(sub) in getattr(textures, "decals", {}):
            return textures.material(section, sub, shared)
        kind = textures.texturing.material(section, sub)
        if dsf_materials.is_atlas_kind(kind):  # Chassis, a gloss copy of Lights, the blur disc's copy
            return textures.material(section, sub, shared)
        if kind == "skip" and not is_blur_disc(sub):
            return None
    if is_blur_disc(sub):  # no blur picture in the atlas: the shared disc and its texture
        return shared.get("spoke_disc") or SPOKE_DISC
    role = wheel_role(sub.material)
    if role is None:
        return None
    if (
        role in ("rim", "inner", "chrome")
        and textures is not None
        and getattr(textures.texturing, "wheel_blur_enabled", False)
    ):
        return shared.get("wheel_blur") or WHEEL_BLUR_SHARED
    return tyre


def is_blur_disc(sub) -> bool:
    """A subsection of wheel_blur_section's disc."""
    from dsfforza.convert import forza_materials as fm

    return sub.material == fm.WHEEL_BLUR_TECHNIQUE


def is_rotor(sub) -> bool:
    """A subsection of brake_rotor_section's rotor."""
    return sub.material.startswith("dsf_rotor_") and sub.material in WHEEL_UV
