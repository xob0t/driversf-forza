"""Optional WebGL 2 parity test. Set DSFFORZA_WEBGL_BROWSER to a Chromium executable."""

import base64
import json
import os
import re
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from dsfforza import REPO
from dsfforza.convert import trims
from dsfforza.game import car_render as cr
from dsfforza.game import model_preview

_STRIPE_RGB = (200, 159, 80)  # FM4 LOT_EspritTurbo_80 second ColorStripe (#1202)


def _materials():
    tex = np.array([[[191, 116, 85, 144]]], np.uint8)
    white = np.ones(3)
    paint = cr.Paint((0.2, 0.4, 0.1), (0.1, 0.1, 0.2), power=5, bias=0.25)
    yield "paint", cr.Material("paint", tex, white, packed=True, paint=paint)
    yield "chrome", cr.Material("chrome", tex, white, packed=True)
    yield "tyre", cr.Material("tyre", tex, white, packed=True)
    yield "wheel", cr.Material("wheel", tex, white)
    decal = cr.Material("textured", tex, white, paint=paint, decal=True, paint_blend=True, program="paint")
    yield "paint decal", decal
    yield "gold artwork", replace(decal, texture=np.array([[[*_STRIPE_RGB, 144]]], np.uint8))
    yield "stripe", replace(decal, alpha_test=True, decal_coat=(0.3, 0.8))
    yield (
        "decal",
        replace(decal, program="decal", shading=cr.Shading(1, 0.1, 0.6, 1, 0.3, 5, phong=True), cube_tint=0.6),
    )
    surface = trims.Surface(-1, (0, 0, 0, 0), (0.1, 0.4, 0.2, -0.2), (0.002, 0.001, 0, 5), (0.4, 0.1, 0, 0.2), 0.4, 1)
    trim = cr.Material("textured", tex, white, trim=surface)
    yield "constant", trim
    yield "ambient", replace(trim, trim=replace(surface, mode=(0, 0, 1, 0)))
    yield "frame", replace(trim, trim=replace(surface, mode=(1, 1, 0, 0)))
    yield "trim alpha", replace(trim, kind="trim_alpha", trim=replace(surface, mode=(1, 0, 0, 0), clip=0))
    for alpha in (127, 128):
        selector = np.array([[[0, 0, 0, alpha]]], np.uint8)
        yield f"carbon {alpha}", replace(trim, texture=selector, trim=replace(surface, mode=(0, 0, 0, 1)), weave=tex)
    yield "glass", cr.Material("glass", None, white)
    yield "glass hole", cr.Material("glass", np.zeros_like(tex), white, glass_texkill=True)
    opt = cr.Optics("backing", glass_color=(0.6, 0.3, 0.4, 0.2), spec_intensity=0.3, spec_power=5)
    for kind, settings in [
        ("backing", opt),
        ("backing", replace(opt, is_fm4=True)),
        ("glass", replace(opt, mode="lamp_glass")),
        ("glass", replace(opt, mode="lamp_glass", is_lamp_glass=True, max_opacity=0.6)),
        ("cover", replace(opt, mode="cover")),
        ("cover", replace(opt, mode="cover", is_textured=True)),
        ("mul", replace(opt, mode="mul", scale=(0.8, 2, 1), bias=(0.2, 0, 0))),
        ("refl", replace(opt, mode="refl", direct=0.8)),
    ]:
        variant = (
            "FM4"
            if settings.is_fm4
            else "lamp"
            if settings.is_lamp_glass
            else "textured"
            if settings.is_textured
            else "base"
        )
        yield f"optics {kind} {variant}", cr.Material("optics_" + kind, tex, white, optics=settings)


def _case(name, mat):
    # Both cameras look down -Z at the centre pixel. A coloured surface
    # behind each transparent layer exercises blending before the grade.
    back = cr.Material("textured", None, np.array([0.2, 0.3, 0.4]))
    pos = np.array([[[-1, -1, 0], [1, -1, 0], [0, 1, 0]]] * 2, np.float32)
    pos[1, :, 2] = -0.1
    normal = np.broadcast_to(np.array([-0.6, 0, 0.8], np.float32), pos.shape)
    fibre = np.broadcast_to(np.array([0.8, 0, 0.6], np.float32), pos.shape)
    scene = cr.Scene(
        pos,
        normal,
        np.full((2, 3, 2), 0.5),
        np.full((2, 3), 0.3),
        np.array([0, 1]),
        [mat, back],
        fibre=fibre if mat.weave is not None else None,
    )
    frame = cr.rasterize(scene, cr._View(scene, cr.Camera(0, 0, 2), 11, 11))
    rgb, a = cr.shade(scene, frame, cr.GARAGE_STUDIO, shadow=False)
    pixel = cr.to_rgba(rgb, a, 11, 11, cr.GARAGE_STUDIO)[5, 5]
    palette = []
    if mat.decal:
        gold = cr._srgb_to_linear(np.array(_STRIPE_RGB) / 255).tolist()
        for stripe in (gold, None):
            palette.append(
                {
                    "paint": {**asdict(mat.paint), "stripe": stripe},
                    "shading": asdict(cr.SHADING["paint"]),
                    "swatch": [0, 0, 0],
                }
            )
    with patch.object(model_preview, "_load", return_value=(scene, palette, None)):
        packet = model_preview.pack(Path("vanilla.sp"), Path("car.sp"))
    return name, base64.b64encode(packet).decode(), pixel.tolist()


@unittest.skipUnless(os.environ.get("DSFFORZA_WEBGL_BROWSER"), "optional headless Chromium WebGL test")
class TestWebModelPixels(unittest.TestCase):
    def test_garage_pixels(self):
        cases = [_case(name, mat) for name, mat in _materials()]
        renderer = (REPO / "web/model-renderer.js").read_text(encoding="utf-8").replace("export ", "")
        script = """
const results = cases.map(([name, data]) => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 11;
  const renderer = createRenderer(canvas, Uint8Array.from(atob(data), c=>c.charCodeAt(0)));
  const gl = canvas.getContext("webgl2");
  const pixels = [];
  for (const colour of [undefined,...renderer.swatches.keys()]) for (const unlit of [false,true]) {
    renderer.render({yaw:0,pitch:0,lengths:2,pan:[0,0],zoom:1,unlit,colour});
    const pixel = new Uint8Array(4);
    gl.readPixels(5,5,1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);
    if (gl.getError()) throw Error(name);
    pixels.push([...pixel]);
  }
  renderer.dispose();
  return pixels;
});
document.body.textContent = JSON.stringify(results);
"""
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "test.html"
            page.write_text(
                f"<body><script>try {{ {renderer}\nconst cases={json.dumps(cases)};{script} }} catch(e) {{document.body.textContent=e.stack}}</script></body>",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    os.environ["DSFFORZA_WEBGL_BROWSER"],
                    "--headless",
                    "--dump-dom",
                    "--enable-unsafe-swiftshader",
                    "--use-angle=swiftshader",
                    "--no-first-run",
                    f"--user-data-dir={folder}/profile",
                    page.as_uri(),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=90,
            )
        body = re.search(r"<body>(.*?)</body>", result.stdout, re.S)
        self.assertIsNotNone(body, result.stderr[-1000:])
        self.assertTrue(body[1].startswith("["), body[1][:1000])
        pixels = json.loads(body[1])
        for (name, _, expected), (lit, unlit, *variants) in zip(cases, pixels, strict=True):
            with self.subTest(name=name):
                np.testing.assert_allclose(lit, expected, atol=1)
                if name.startswith("carbon"):
                    np.testing.assert_allclose(unlit, [89, 170, 124, 255], atol=1)
                if variants:
                    self.assertEqual(variants[2:], [lit, unlit])  # switching back clears the stripe
        by_name = {case[0]: values for case, values in zip(cases, pixels, strict=True)}
        self.assertEqual(len(by_name), len(cases))
        # Same atlas alpha over paint, same diffuse budget and transmission.
        np.testing.assert_allclose(by_name["paint decal"][2:4], by_name["gold artwork"][:2], atol=1)
        self.assertNotEqual(by_name["paint decal"][1], by_name["paint decal"][3])
        self.assertEqual(by_name["decal"][2:4], by_name["decal"][:2])  # badges keep their own ink
