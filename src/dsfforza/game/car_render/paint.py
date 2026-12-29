"""Garage paint selection and wheel placement at rest."""

from __future__ import annotations

import struct

import numpy as np

from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game.car_render.model import DEFAULT_PAINT, Paint


def picture_paint(
    c2, c3, power: float, bias: float, metallic: bool, *, reflection: float = 0.5, stripe=None, base_index=0
) -> Paint:
    """Palette entry passed through unchanged, matching GPCH 26 (PixelShader.hlsl:337:
    c44 = g_fresnelpower, c42 = g_fresnelbias with no floor or cap; research/paint-re.md,
    "Fresnel", and research/gui-assets.md, "Paint override experiment")."""
    return Paint(
        tuple(c2), tuple(c3), power, bias, metallic, reflection=reflection, stripe=stripe, base_index=base_index
    )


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
        return Paint.entry(paint.spsp_params(stream, spss.children[max(0, min(index, len(spss.children) - 1))]))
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
            base_index=Paint.sheet(params),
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


def _upright_offsets(h, hubs) -> dict[tuple[int, int], float]:
    """Body-space Y travel by semantic 9 (transform slot, model) pair."""
    from dsfforza.convert.forza2dsf.hubs import CORNERS

    # Driver 1.04 008A3D34 selects the wheel transform without spin for
    # these roles. Follow the matching type-2 record's +0x42 wheel index,
    # even when the upright isn't its parent (research/wheels.md, #267).
    raw = h.vec4s("wheels")
    travel = {
        CORNERS[r.role][1]: hubs[r.wheel][0][1] - raw[r.wheel][1]
        for r in h.records
        if r.type == 2 and r.role in CORNERS and 0 <= r.wheel < len(hubs)
    }
    return {
        (r.slot, r.model): travel[r.role]
        for r in h.records
        if r.type == 1 and r.role in travel and r.slot >= 0 and r.model >= 0
    }


def _silhouette_hubs(stream, full, ext) -> tuple[list, dict[int, list[int]], dict[tuple[int, int], float]]:
    """Rest wheel hubs, per-exterior-part hub indices and upright travel."""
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
    return hubs, _wheel_part_hubs(h, part_ids, kind=2), _upright_offsets(h, hubs)
