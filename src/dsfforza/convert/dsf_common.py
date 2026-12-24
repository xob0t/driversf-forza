"""Shared DSF material UIDs, layouts, and Forza <-> DSF Placement (zero-cycle leaf module)."""

from __future__ import annotations

from dataclasses import dataclass

# --- DSF shared materials, identified by rendering the Desanne's submodels per material.
PAINT = bytes.fromhex("001283358afd1027")
GLASS = bytes.fromhex("001283369afd1027")
TRIM = bytes.fromhex("0012833b12fe1027")
TYRE = bytes.fromhex("00128337b2fd1027")
# Their *_LOD1 twins (GLOBAL_Chassis_LOD1, _Glass_LOD1, _Chassis_Simple_LOD1, _Tyre_LOD1):
# what vanilla clean exterior entries use (paint and trim in 149 of 150, tyres in 150,
# glass in 145; the full-entry materials in at most 8, for a few hundred triangles).
# Converted exteriors used the full-entry ones, and the player's car, which the
# chase camera draws from that entry, came out wrong where the full-entry shaders
# read per-car constants: the DMC-12's stainless entry (copied from vanilla 171, same
# shader maths) drew near black (research/lights.md, "The DMC-12 came out black").
PAINT_LOD1 = bytes.fromhex("10122b9653b14e2a")
GLASS_LOD1 = bytes.fromhex("10122b9953b14e2a")
TRIM_LOD1 = bytes.fromhex("10122b9753b14e2a")
TYRE_LOD1 = bytes.fromhex("10122b9b53b14e2a")
# Chrome (Forza's chrome techniques: bumpers, window frames, drip rails). Vanilla
# full entries draw their chrome with GLOBAL_LOD_Chrome (96 of 150 vehicles,
# 374k triangles; GLOBAL_Chassis_Chrome in 9) and clean exteriors with
# GLOBAL_Chassis_Chrome (148 of 150, 322k triangles; GLOBAL_LOD_Chrome in 8),
# both stride 32, MODL flag 5, sampling the shared chassis texture (reflection
# amount 1, specular power 150; the trim material has specular intensity 0.01).
CHROME = bytes.fromhex("a012f01306d57a2a")  # GLOBAL_LOD_Chrome
CHROME_LOD1 = bytes.fromhex("00128338d7fd1027")  # GLOBAL_Chassis_Chrome
# GLOBAL_Wheel_Blur(_LOD1): alpha-blended sharp rim on shared tyre atlas, MODL flag 7.
WHEEL_BLUR_SHARED = bytes.fromhex("001251d20eeac228")  # GLOBAL_Wheel_Blur (SSIC)
WHEEL_BLUR_SHARED_LOD1 = bytes.fromhex("10122b9d53b14e2a")  # GLOBAL_Wheel_Blur_LOD1
# GLOBAL_Wheel_Blur_SpokeDisc(_LOD1): alpha-blended, MODL flag 7 in every vanilla wheel part
# that has it.
SPOKE_DISC = bytes.fromhex("001262258aa7c428")  # GLOBAL_Wheel_Blur_SpokeDisc (SSIC)
SPOKE_DISC_LOD1 = bytes.fromhex("10122b9e53b14e2a")  # GLOBAL_Wheel_Blur_SpokeDisc_LOD1

# Vertex stride each material was used with in the Desanne, and MODL render flag
# (the _LOD1 twins: the same in vanilla exteriors, e.g. 147, 171, 227). Read only:
# each conversion adds its host's own materials to a copy (Builder.layout).
MATERIAL_LAYOUT: dict[bytes, tuple[int, int]] = {
    PAINT: (32, 5),
    GLASS: (28, 7),
    TRIM: (28, 5),
    TYRE: (20, 5),
    CHROME: (32, 5),
    PAINT_LOD1: (32, 5),
    GLASS_LOD1: (28, 7),
    TRIM_LOD1: (28, 5),
    TYRE_LOD1: (20, 5),
    CHROME_LOD1: (32, 5),
    WHEEL_BLUR_SHARED: (20, 7),
    WHEEL_BLUR_SHARED_LOD1: (20, 7),
    SPOKE_DISC: (20, 7),
    SPOKE_DISC_LOD1: (20, 7),
}

SHARED: dict[str, bytes | None] = {
    "paint": PAINT,
    "glass": GLASS,
    "trim": TRIM,
    "tyre": TYRE,
    "chrome": CHROME,
    "wheel_blur": WHEEL_BLUR_SHARED,
    "spoke_disc": SPOKE_DISC,
    "skip": None,
}
SHARED_EXTERIOR: dict[str, bytes | None] = {
    "paint": PAINT_LOD1,
    "glass": GLASS_LOD1,
    "trim": TRIM_LOD1,
    "tyre": TYRE_LOD1,
    "chrome": CHROME_LOD1,
    "wheel_blur": WHEEL_BLUR_SHARED_LOD1,
    "spoke_disc": SPOKE_DISC_LOD1,
    "skip": None,
}
ROLE_OF: dict[bytes, str] = {PAINT: "paint", GLASS: "glass", TRIM: "trim", TYRE: "tyre", CHROME: "chrome"}

SHARED_ATLAS_MATERIALS: frozenset[bytes] = frozenset(
    {
        PAINT,  # GLOBAL_Chassis (paint)
        PAINT_LOD1,  # GLOBAL_Chassis_LOD1
        TRIM,  # GLOBAL_Chassis_Simple (trim)
        TRIM_LOD1,  # GLOBAL_Chassis_Simple_LOD1
        CHROME_LOD1,  # GLOBAL_Chassis_Chrome
        CHROME,  # GLOBAL_LOD_Chrome
    }
)
TYRE_UIDS: frozenset[bytes] = frozenset({TYRE, TYRE_LOD1})
WHEEL_BLUR_UIDS: frozenset[bytes] = frozenset({WHEEL_BLUR_SHARED, WHEEL_BLUR_SHARED_LOD1})


@dataclass
class Placement:
    """Forza body space to the host's: a 180-degree turn about y, then a
    translation. Both use +y up, but Forza's front is at -z (370Z headlights
    and front bumper at z = -2.0) and DSF's at +z (Desanne front hubs at
    z = +1.583). Without the turn the car drives backwards (runs
    20261022-002224 and -004928 show the 370Z's nose facing the chase
    camera). The turn is a proper rotation, so triangle winding is kept."""

    dy: float
    dz: float

    def point(self, p) -> tuple[float, float, float]:
        return (-p[0], p[1] + self.dy, -p[2] + self.dz)

    def points_array(self, pos):
        import numpy as np

        arr = np.asarray(pos, dtype=np.float64)
        out = np.empty_like(arr)
        out[..., 0] = -arr[..., 0]
        out[..., 1] = arr[..., 1] + self.dy
        out[..., 2] = -arr[..., 2] + self.dz
        return out

    def forza(self, p) -> tuple[float, float, float]:
        """point's inverse: a host-space point in Forza body space."""
        return (-p[0], p[1] - self.dy, -(p[2] - self.dz))

    @staticmethod
    def normal(n) -> tuple[float, float, float]:
        return (-n[0], n[1], -n[2])
