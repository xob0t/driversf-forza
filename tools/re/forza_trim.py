"""Replay the exterior carbon and grille equations against both race effects.

Run tools/re/forza_lens.py extract first, then uv run python tools/re/forza_trim.py.
No game asset or measured screen colour is a test fixture.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from dsfforza import REPO

sys.path.insert(0, str(Path(__file__).parent))
import fxl
import xenos


def vertex(data, shader, game, *, carbon):
    # Machine skips vertex fetch, so supply the destination registers of
    # each shader's opening vf31 instructions directly.
    registers = fxl.constant_file(shader, data)
    registers[43] = [0, 0, 0, 1]  # identity part rotation
    registers[124] = [2, 3, -5, 7]  # uv1CompressionFactors
    u, v = 0.25, 0.75
    if carbon:
        inputs = {1: [1, 2, 3, 4], 2: [u, v, 0, 0]}
        scale, index = 1.25, 159 if game == "fh1" else 130
    else:
        inputs = {0: [0, u, v, 0]} if game == "fh1" else {3: [u, v, 0, 0]}
        scale, index = -0.68, 157 if game == "fh1" else 128
    registers[index] = [scale] * 4
    out = xenos.Machine(shader.code, registers, {}, None).run(inputs)
    np.testing.assert_allclose(out[0][:2], np.array([2 + 3 * u, -5 + 7 * v]) * scale)
    if carbon:
        # Quaternion (1,2,3,4)/sqrt(30), swapping the carbin Y and Z axes.
        basis = np.array([out[i][:3] for i in (1, 5, 6)])
        np.testing.assert_allclose(basis, np.array([[2, -5, 14], [11, 10, 2], [-10, 10, 5]]) / 15)


def pixel(data, shader, game, alpha, xy, light, spec):
    regs = fxl.constant_file(shader, data)
    # FH1 c124..132 map to FM4 c85..93. Suppress fog and the environment,
    # give the pixel unit shadow visibility and no dynamic light map.
    start = 124 if game == "fh1" else 85
    for n in (47, 52, 57, 60, 113, *range(start, start + 9)):
        regs[n] = [0.0] * 4
    regs[60] = [0, 1, 0, 0]  # FM4 track light map range
    regs[42] = [1, 1, 1, 1]
    regs[43] = [*light, 0]
    eye = np.array([0.8, 0.6, 0])
    regs[59] = [*eye, 0]
    regs[168 if game == "fh1" else 84] = [1.95] * 4
    regs[start + 2] = [0.1] * 4
    regs[start + 3] = [0.5] * 4
    regs[start + 4] = [spec] * 4
    regs[start + 5] = [12] * 4
    regs[start + 6] = [1] * 4
    inputs = {1: [1, 0, 0, 0], 2: [0, 0, 0, 1], 4: [0, 0, 0, 1], 5: [0, 1, 0, 0], 6: [0, 0, 1, 0], 7: [0, 0, 0, 1]}

    def fetch(slot, _coords):
        return {1: [0, 0, 0, alpha], 2: [*xy, 0, 0], 10: [1] * 4, 13: [1] * 4}.get(slot, [0] * 4)

    output = xenos.Machine(shader.code, regs, {}, fetch).run(inputs)
    bump = np.array([np.sqrt(1 - np.dot(xy, xy)), -xy[0], xy[1]])
    reflected = 2 * np.dot(eye, bump) * bump - eye
    albedo = 0.3 if alpha < 0.5 else 0.42
    expected = albedo * max(0, np.dot(light, bump)) + spec * max(0, np.dot(light, reflected)) ** 12
    np.testing.assert_allclose(np.square(output[0][:3]), expected, atol=1e-7)


if __name__ == "__main__":
    for game in ("fh1", "fm4"):
        data = (REPO / "out/re3" / game / "media/shaders/cars/shaders_v16.fxobj").read_bytes()
        for tech in fxl.Effect(data).techniques():
            carbon = tech.name in ("carbon_fiber", "carbon_fiber2", "carbon_fiber3")
            if not carbon and tech.name not in ("grille1", "grille1_alpha", "grille2", "grille2_alpha"):
                continue
            race = tech.passes[0]
            vertex(data, race.vs, game, carbon=carbon)
            if carbon:
                for a in (0, 0.5, 1):
                    for xy in ((0, 0), (0.3, -0.4)):
                        for light in ([1, 0, 0], [0.8, -0.6, 0], [0.8, 0, -0.6]):
                            for spec in (0, 0.25):
                                pixel(data, race.ps, game, a, xy, light, spec)
            print(game, tech.name, hex(race.vs.offset), hex(race.ps.offset), "ok")
