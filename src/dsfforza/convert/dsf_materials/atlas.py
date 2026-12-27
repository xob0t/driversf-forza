"""Convert texels, render the chassis atlas and encode its DDS mip chain."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import (
    CHASSIS_ALPHA_GAIN,
    CHASSIS_ALPHA_LUM,
    PAINT_THROUGH_ALPHA,
    PAINT_THROUGH_MIN_RGB,
    _paint_through,
)
from dsfforza.convert.dsf_materials.regions import PAD, SOLID_CELL, Region
from dsfforza.formats.dds import dds_file


class _AtlasMixin:
    def _trim_family(self, scale: float, *, premultiply: bool) -> str:
        """Give trim pictures their own opaque sheet before box filtering.

        The same UVs can also feed paint or a cutout. Never change the base sheet.
        Alpha has already done its job here, so neither the scalar, vectorized nor
        accelerated converter can substitute plain paint for light trim RGB.
        """
        from dsfforza.convert import trim_art

        mode = "frame" if premultiply else "rgb"
        family = fm.SCALED_SEP.join((fm.NODAMAGE, mode, fm.scale_key(scale)))
        if family not in self.atlases._cache:
            w, h, raw = self.atlases.get(fm.NODAMAGE)
            texels = np.frombuffer(raw, np.uint8).reshape(-1, 4)
            out = np.empty_like(texels)
            out[:, :3] = trim_art.chart_rgb(texels, scale, premultiply=premultiply)
            out[:, 3] = 255
            self.atlases._cache[family] = (w, h, out.tobytes())
        return family

    def _convert_texels_batch(self, family: str, rgba: np.ndarray) -> np.ndarray:
        """Vectorized exact equivalent of _convert_texel on an (..., 4) uint8/int array -> (..., 4) uint8."""
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return rgba.astype(np.uint8, copy=True)
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
            from dsfforza.convert import lamp_shaders

            out_raw = rgba.astype(np.uint8, copy=True)
            out_raw[..., :3] = lamp_shaders.PWL_TO_SRGB_LUT[out_raw[..., :3]]
            return out_raw
        r = rgba[..., 0].astype(np.int64, copy=True)
        g = rgba[..., 1].astype(np.int64, copy=True)
        b = rgba[..., 2].astype(np.int64, copy=True)
        a = rgba[..., 3].astype(np.int64, copy=True)
        base_fam = fm.base_family(family)
        floor = self.lift.get(base_fam)
        if floor:
            scale_f = (255 - floor) / 255.0
            r = (floor + r * scale_f).astype(np.int64)
            g = (floor + g * scale_f).astype(np.int64)
            b = (floor + b * scale_f).astype(np.int64)
        is_nodamage = base_fam == fm.NODAMAGE
        tone = self.tone.get(base_fam)
        if tone:
            pt = is_nodamage & (a < PAINT_THROUGH_ALPHA) & (np.minimum(np.minimum(r, g), b) > PAINT_THROUGH_MIN_RGB)
            k, sat = tone
            grey = (r + g + b) / 3.0
            nr = np.clip(((grey + (r - grey) * sat) * k).astype(np.int64), 0, 255)
            ng = np.clip(((grey + (g - grey) * sat) * k).astype(np.int64), 0, 255)
            nb = np.clip(((grey + (b - grey) * sat) * k).astype(np.int64), 0, 255)
            r, g, b = np.where(pt, r, nr), np.where(pt, g, ng), np.where(pt, b, nb)
        lum = (r + g + b) / 3.0
        out_a = np.clip(((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN).astype(np.int64), 0, 255)
        out = np.stack((r, g, b, out_a), axis=-1).astype(np.uint8)
        if is_nodamage:
            pt = (a < PAINT_THROUGH_ALPHA) & (np.minimum(np.minimum(r, g), b) > PAINT_THROUGH_MIN_RGB)
            if pt.any():
                out[pt] = self.plain
        return out

    def _convert_texel(self, family: str, r: int, g: int, b: int, a: int) -> tuple[int, int, int, int]:
        """Forza texel -> DSF conventions (alpha = specular / glow mask)."""
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return r, g, b, a  # wheel ramp and FH4 lens sheet already use the output transfer
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
            from dsfforza.convert import lamp_shaders

            lut = lamp_shaders.PWL_TO_SRGB_LUT
            return int(lut[r]), int(lut[g]), int(lut[b]), a
        floor = self.lift.get(fm.base_family(family))
        if floor:
            r, g, b = (int(floor + c * (255 - floor) / 255) for c in (r, g, b))
        tone = self.tone.get(fm.base_family(family))
        if tone and not _paint_through(family, r, g, b, a):
            k, sat = tone
            grey = (r + g + b) / 3
            r, g, b = (max(0, min(255, int((grey + (c - grey) * sat) * k))) for c in (r, g, b))
        if _paint_through(family, r, g, b, a):
            return self.plain  # paint-through body texel
        lum = (r + g + b) / 3
        return r, g, b, max(0, min(255, int((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN)))

    def render(self) -> bytearray:
        """The atlas as RGBA8 (plain paint colour where nothing is placed). Each
        region texel is the box average of the source texels under it, converted
        (_convert_texel); the sums come from a summed-area table."""
        width, height = self.size
        inside = all(
            r.dst[0] >= 0 and r.dst[1] >= 0 and r.dst[0] + r.size[0] <= width and r.dst[1] + r.size[1] <= height
            for family in self.families
            for r in self.regions[family]
        ) and all(
            x >= 0 and y >= 0 and x + SOLID_CELL <= width and y + SOLID_CELL <= height for x, y in self.solids.values()
        )
        if not inside:  # a region past the atlas edge: the texel loop (it wraps into the next row)
            return self._render_texels()
        import hashlib

        buf = bytearray(bytes(self.plain) * (width * height))
        out = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 4)
        # The converted blocks of the last render, by region, kept while the region and its
        # source texels are the same. Skip hashing & copying on the first render (most atlases
        # are rendered once); populate the cache only if render() is called again.
        kept = getattr(self, "_render_kept", None) or {}
        cache_blocks = bool(getattr(self, "_render_seen", False))
        self._render_seen = True
        self._render_kept = {} if cache_blocks else None
        for family in self.families:
            if not self.regions[family]:
                continue
            sw, sh, src = self.atlases.get(family)
            texels_in = np.frombuffer(src, dtype=np.uint8).reshape(sh, sw, 4)
            digest = hashlib.blake2b(src).digest() if cache_blocks else b""
            for n_region, r in enumerate(self.regions[family]):
                if r.size[0] <= 0 or r.size[1] <= 0:
                    continue
                s = self._scale_of(r)
                cut = self.cutout_colour is not None and (family, n_region) in self.alpha_only
                if cache_blocks:
                    key = (family, n_region, r.src, r.dst, r.size, s, cut, digest)
                    if key in kept:
                        block, cut_mask = kept[key]
                        self._render_kept[key] = kept[key]
                        block = block.copy()
                    else:
                        block, cut_mask = self._render_block(family, r, s, texels_in)
                        self._render_kept[key] = (block.copy(), cut_mask)
                    if cut:
                        block[cut_mask] = self.cutout_colour
                    out[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]] = block
                elif not self._render_block_direct(family, r, s, texels_in, out, cut=cut):
                    block, cut_mask = self._render_block(family, r, s, texels_in)
                    if cut:
                        block[cut_mask] = self.cutout_colour
                    out[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]] = block
        for key, (x0, y0) in self.solids.items():
            out[y0 : y0 + SOLID_CELL, x0 : x0 + SOLID_CELL] = self.solid_colours[key]
        del out
        return buf

    def _render_block_params(self, family: str):
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return 0, False, 0.0, None, None
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
            from dsfforza.convert import lamp_shaders

            return 1, False, 0.0, None, lamp_shaders.PWL_TO_SRGB_LUT
        base_fam = fm.base_family(family)
        return (
            2,
            base_fam == fm.NODAMAGE,
            float(self.lift.get(base_fam) or 0.0),
            self.tone.get(base_fam),
            None,
        )

    def _render_block_direct(
        self, family: str, r: Region, s: float, texels_in: np.ndarray, out: np.ndarray, *, cut: bool
    ) -> bool:
        from dsfforza import _accel

        mode, is_nodamage, lift_floor, tone, pwl_lut = self._render_block_params(family)
        fast = _accel.atlas_render_block(
            texels_in,
            r.src[0],
            r.src[1],
            r.size[0],
            r.size[1],
            PAD,
            s,
            mode,
            is_nodamage=is_nodamage,
            lift_floor=lift_floor,
            tone=tone,
            plain_rgba=self.plain,
            pwl_lut=pwl_lut,
            cutout_rgba=self.cutout_colour if cut else None,
            dst_out=out,
            dst_x=r.dst[0],
            dst_y=r.dst[1],
            need_cut_mask=False,
        )
        return fast is not None

    def _render_block(self, family: str, r: Region, s: float, texels_in: np.ndarray):
        """One region's texels for render(), converted (_convert_texel) before the cutout
        colour: (block, the boxes whose mean alpha is under 128)."""
        from dsfforza import _accel

        mode, is_nodamage, lift_floor, tone, pwl_lut = self._render_block_params(family)
        fast = _accel.atlas_render_block(
            texels_in,
            r.src[0],
            r.src[1],
            r.size[0],
            r.size[1],
            PAD,
            s,
            mode,
            is_nodamage=is_nodamage,
            lift_floor=lift_floor,
            tone=tone,
            plain_rgba=self.plain,
            pwl_lut=pwl_lut,
            need_cut_mask=True,
        )
        if fast is not None:
            return fast
        sh, sw = texels_in.shape[:2]
        inv_s = 1.0 / s
        fy0 = r.src[1] + (np.arange(r.size[1], dtype=np.float64) - PAD) / s
        y0 = np.clip(np.floor(fy0).astype(np.int64), 0, sh - 1)
        y1 = np.maximum(y0 + 1, np.minimum(sh, np.floor(fy0 + inv_s).astype(np.int64)))
        fx0 = r.src[0] + (np.arange(r.size[0], dtype=np.float64) - PAD) / s
        x0 = np.clip(np.floor(fx0).astype(np.int64), 0, sw - 1)
        x1 = np.maximum(x0 + 1, np.minimum(sw, np.floor(fx0 + inv_s).astype(np.int64)))
        top, left = int(y0.min()), int(x0.min())
        bot, right = int(y1.max()), int(x1.max())
        rh, rw = bot - top, right - left
        y0_rel, y1_rel = y0[:, None] - top, y1[:, None] - top
        x0_rel, x1_rel = x0[None, :] - left, x1[None, :] - left
        n = ((y1_rel - y0_rel) * (x1_rel - x0_rel))[:, :, None]
        if ((y1_rel - y0_rel) == 1).all() and ((x1_rel - x0_rel) == 1).all():
            mean = texels_in[y0[:, None], x0[None, :]].astype(np.int64)
        else:
            # The summed-area table of the source texels under this region only:
            # the same integer box sums as a table of the whole atlas. Computed in-place in
            # int32 whenever the worst-case sum fits (<= 2^31 - 1, e.g. up to 2048x4096) so a
            # 2048x2048 _LOD0 atlas uses 64 MiB instead of three simultaneous 128 MiB int64 arrays.
            dtype = np.int32 if rh * rw * 255 <= 0x7FFF_FFFF else np.int64
            table = np.zeros((rh + 1, rw + 1, 4), dtype=dtype)
            inner = table[1:, 1:]
            inner[:] = texels_in[top:bot, left:right]
            np.cumsum(inner, axis=0, out=inner)
            np.cumsum(inner, axis=1, out=inner)
            acc = table[y1_rel, x1_rel] - table[y0_rel, x1_rel] - table[y1_rel, x0_rel] + table[y0_rel, x0_rel]
            mean = (acc // n).astype(np.int64, copy=False)
        block = self._convert_texels_batch(family, mean)
        return block, mean[:, :, 3] < 128

    def _render_texels(self) -> bytearray:
        """render() texel by texel (for layouts past the atlas edge)."""
        width, height = self.size
        out = bytearray(bytes(self.plain) * (width * height))
        for family in self.families:
            if not self.regions[family]:
                continue
            sw, sh, src = self.atlases.get(family)
            for n_region, r in enumerate(self.regions[family]):
                s = self._scale_of(r)
                cut = self.cutout_colour is not None and (family, n_region) in self.alpha_only
                for dy in range(r.size[1]):
                    y = r.dst[1] + dy
                    fy0 = r.src[1] + (dy - PAD) / s
                    y0 = max(0, min(sh - 1, int(math.floor(fy0))))
                    y1 = max(y0 + 1, min(sh, int(math.floor(fy0 + 1 / s))))
                    for dx in range(r.size[0]):
                        x = r.dst[0] + dx
                        fx0 = r.src[0] + (dx - PAD) / s
                        x0 = max(0, min(sw - 1, int(math.floor(fx0))))
                        x1 = max(x0 + 1, min(sw, int(math.floor(fx0 + 1 / s))))
                        acc = [0, 0, 0, 0]
                        for yy in range(y0, y1):
                            o = (yy * sw + x0) * 4
                            row = src[o : o + (x1 - x0) * 4]
                            for c in range(4):
                                acc[c] += sum(row[c::4])
                        n = (y1 - y0) * (x1 - x0)
                        texel = self._convert_texel(family, *(v // n for v in acc))
                        if cut and acc[3] // n < 128:
                            texel = self.cutout_colour
                        o = (y * width + x) * 4
                        out[o : o + 4] = bytes(texel)
        for key, (x0, y0) in self.solids.items():
            colour = bytes(self.solid_colours[key])
            for y in range(y0, y0 + SOLID_CELL):
                o = (y * width + x0) * 4
                out[o : o + SOLID_CELL * 4] = colour * SOLID_CELL
        return out

    def dds(self, template: bytes | None = None) -> bytes:
        if not getattr(self, "_dds_seen", False):
            self._dds_seen = True
            return dds_file(self.render(), *self.size, self.mips, template, self.fourcc)
        if getattr(self, "_dds_reuse", None) is None:
            self._dds_reuse = {}  # dds_file's blocks of the last encoding
        return dds_file(self.render(), *self.size, self.mips, template, self.fourcc, reuse=self._dds_reuse)
