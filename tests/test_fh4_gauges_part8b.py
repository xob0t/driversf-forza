"""Unit tests for #935 Part 8B FH4 digital gauge derived rules.

Covers:
1. Derived `DG1_Arial -> Horizon_A.vfont` fallback from `Fonts.zip/fontsettings.xml` at `dy = 0.000`.
2. Transparent-canvas zero-init (`st.rgb = zeros`) before `BG_merged` or alpha-blended first layers.
3. Skipping unreferenced non-DSF-channel text bindings while enforcing strict live-channel disjointness.
"""

from __future__ import annotations

import struct
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np

from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.fh4_gauges import canvas as fh4_canvas
from dsfforza.convert.fh4_gauges import resources as res
from dsfforza.formats import carbin

_NS = (
    'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
    'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
    'xmlns:f="clr-namespace:ForzaUI"'
)


def _page(children: str, *, resources: str = "", background: str | None = "Black") -> ET.Element:
    bg_attr = f' Background="{background}"' if background is not None else ""
    return ET.fromstring(
        f"<Page {_NS}>"
        f"<Page.Resources>{resources}</Page.Resources>"
        f'<Canvas x:Name="LayoutRoot" Width="1280" Height="720"{bg_attr}>{children}</Canvas>'
        f"</Page>"
    )


def _pack_vfont(
    family: str, glyphs: dict[str, tuple[float, np.ndarray]], *, ascent: float = 0.87841796875
) -> tuple[bytes, bytes]:
    """Serialize a minimal valid FH4 single-page `.vfont` / `.vfont0` pair."""
    entries = sorted(glyphs.items(), key=lambda kv: ord(kv[0]))
    count = len(entries)
    hdr = bytearray(196 + count * 28 + 12)
    hdr[: len(family)] = family.encode("ascii")
    struct.pack_into("<4H", hdr, 128, count, 0, 1, 1)
    struct.pack_into("<f", hdr, 144, ascent)
    page = bytearray()
    for i, (ch, (adv, tris)) in enumerate(entries):
        offset = len(page)
        verts = tris.reshape(-1, 4).astype("<f2")
        nv = len(verts)
        ni = nv
        struct.pack_into("<IfHHI", hdr, 196 + i * 28, ord(ch), adv, nv, ni, offset)
        page += struct.pack("<III", ord(ch), nv, ni)
        page += verts.tobytes()
        page += struct.pack(f"<{ni}H", *range(ni))
    struct.pack_into("<III", hdr, len(hdr) - 12, count, len(page), count)
    return bytes(hdr), bytes(page)


def _horizon_a_glyphs(*, include_accent: bool = False) -> dict[str, tuple[float, np.ndarray]]:
    """Monospace linear-positive glyphs for `Horizon_A` (digits `0..9`, `R`, punctuation)."""
    glyphs: dict[str, tuple[float, np.ndarray]] = {}
    chars = list("0123456789R.,:-+° /DNPCF")
    for idx, ch in enumerate(chars):
        adv = 0.45 if ch in "0123456789" else 0.46
        x0 = 0.54 + 0.03 * (idx % 5)
        x1 = x0 + 0.16
        y0 = 0.04 + 0.08 * (idx // 5)
        y1 = y0 + 0.22
        tri_a = np.array([[x0, y0, 0.0, 1.0], [x1, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0]], dtype=float)
        tri_b = np.array([[x0, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0], [x0, y1, 0.0, 1.0]], dtype=float)
        glyphs[ch] = (adv, np.stack([tri_a, tri_b]))
    if include_accent:
        # Accented glyph extending above ascent (0.8784) to y = 0.92 -> min_top_em ~ -0.042 em.
        tri_a = np.array([[0.56, 0.10, 0.0, 1.0], [0.80, 0.10, 0.0, 1.0], [0.80, 0.92, 0.0, 1.0]], dtype=float)
        tri_b = np.array([[0.56, 0.10, 0.0, 1.0], [0.80, 0.92, 0.0, 1.0], [0.56, 0.92, 0.0, 1.0]], dtype=float)
        glyphs["Å"] = (0.60, np.stack([tri_a, tri_b]))
    return glyphs


def _horizon_a_font(*, family: str = "Horizon_A", include_accent: bool = False) -> gauges._Font:
    raw = _horizon_a_glyphs(include_accent=include_accent)
    return gauges._Font(
        family,
        0.87841796875,
        {ch: gauges._Glyph(adv, tris) for ch, (adv, tris) in raw.items()},
        set(),
    )


def _make_mesh(xy: np.ndarray, ix: np.ndarray):
    zero = (0.0, 0.0, 0.0)
    sec = carbin.Section("dash", zero, zero, zero)
    sec.lod0_vertices = [carbin.Vertex((float(x) * 1e-3, float(y) * 1e-3, 0.5), (), (), zero) for x, y in xy]
    sub = carbin.SubSection("interior", 0, 4, (), ix.ravel().tolist())
    sec.subsections.append(sub)
    uv = (xy - (0, 720)) / (1280, -720)
    return sec, sub, uv


def _run_find(
    page: ET.Element,
    sub: carbin.SubSection,
    uv: np.ndarray,
    ix: np.ndarray,
    *,
    fonts: gauges._Font | dict[str, gauges._Font] | None,
    images: dict[str, np.ndarray] | None = None,
):
    imgs = images or {}
    with ZipFile(BytesIO(), "w") as archive:
        archive.writestr("UI/Test.xaml", ET.tostring(page))
        data: dict[tuple[bytes, int], np.ndarray] = {}
        for key, arr in imgs.items():
            blob = key.encode("ascii")
            archive.writestr(f"UI/{key}.swatchbin", blob)
            data[(blob, 13)] = arr
        with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
            return gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=fonts)


class FontSettingsFallbackTests(unittest.TestCase):
    def tearDown(self):
        res._load_dg_fonts.cache_clear()

    def _write_fonts_zip(self, path: Path, xml_text: str | None) -> None:
        ha_hdr, ha_page = _pack_vfont("Horizon_A", _horizon_a_glyphs())
        dg1_hdr, dg1_page = _pack_vfont("DG1_Arial", _horizon_a_glyphs(), ascent=0.9052734375)
        dg2_hdr, dg2_page = _pack_vfont("DG2_LCD", _horizon_a_glyphs(), ascent=0.851)
        with ZipFile(path, "w") as fz:
            if xml_text is not None:
                fz.writestr("fontsettings.xml", xml_text)
            fz.writestr("Horizon_A.vfont", ha_hdr)
            fz.writestr("Horizon_A.vfont0", ha_page)
            fz.writestr("DG1_ArialBold.vfont", dg1_hdr)
            fz.writestr("DG1_ArialBold.vfont0", dg1_page)
            fz.writestr("DG2_LCD-BOLD.vfont", dg2_hdr)
            fz.writestr("DG2_LCD-BOLD.vfont0", dg2_page)

    def test_fontsettings_derives_dg1_arial_to_horizon_a_at_zero_offset(self):
        xml = """
        <FontSettings>
          <FontIncludes>
            <Include lang="*">
              <FontName name="Horizon_A" fileName="Horizon_A.vfont" default="true" preload="true" />
            </Include>
            <Include lang="default">
              <FontName name="DG1_ArialBold" fileName="DG1_ArialBold.vfont" preload="true" />
              <FontName name="DG2_LCD" fileName="DG2_LCD-BOLD.vfont" fallback="Horizon_A" preload="true" />
            </Include>
          </FontIncludes>
        </FontSettings>
        """
        with tempfile.TemporaryDirectory() as tmp:
            zp = Path(tmp) / "Fonts.zip"
            self._write_fonts_zip(zp, xml)
            renderable, all_fonts = res._load_dg_fonts(zp)
        self.assertIn("Horizon_A", renderable)
        self.assertIn("DG2_LCD", renderable)
        self.assertIn("DG1_Arial", renderable)
        self.assertIs(renderable["DG1_Arial"], renderable["Horizon_A"])
        self.assertEqual(renderable["DG1_Arial"].family, "Horizon_A")
        self.assertIs(all_fonts["DG1_Arial"], renderable["Horizon_A"])

    def test_fontsettings_rejects_nonzero_baselineadjust_or_missing_xml(self):
        nonzero_xml = """
        <FontSettings>
          <FontIncludes>
            <Include lang="*">
              <FontName name="Horizon_A" fileName="Horizon_A.vfont" default="true" baselineadjust="0.05" />
            </Include>
            <Include lang="default">
              <FontName name="DG1_ArialBold" fileName="DG1_ArialBold.vfont" />
            </Include>
          </FontIncludes>
        </FontSettings>
        """
        explicit_dg1_xml = """
        <FontSettings>
          <FontIncludes>
            <Include lang="*">
              <FontName name="Horizon_A" fileName="Horizon_A.vfont" default="true" />
            </Include>
            <Include lang="default">
              <FontName name="DG1_Arial" fileName="DG1_ArialBold.vfont" />
            </Include>
          </FontIncludes>
        </FontSettings>
        """
        with tempfile.TemporaryDirectory() as tmp:
            for idx, xml in enumerate((nonzero_xml, explicit_dg1_xml, None)):
                zp = Path(tmp) / f"Fonts_{idx}.zip"
                self._write_fonts_zip(zp, xml)
                renderable, all_fonts = res._load_dg_fonts(zp)
                self.assertNotIn("DG1_Arial", renderable, idx)
                self.assertIn("DG1_Arial", all_fonts, idx)
                self.assertEqual(all_fonts["DG1_Arial"].family, "DG1_Arial", idx)

    def test_dg1_arial_gear_and_speed_render_via_horizon_a_not_dg1_arialbold(self):
        ha = _horizon_a_font()
        dg1_raw = _horizon_a_font(family="DG1_Arial")

        # 1. Live {Binding Gear} with FontFamily="DG1_Arial" -> renders via Horizon_A, rejects DG1_ArialBold.
        g_xy = np.array([[580.0, 280.0], [700.0, 280.0], [700.0, 380.0], [580.0, 380.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, g_sub, g_uv = _make_mesh(g_xy, ix)
        gear_page = _page(
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="595" Canvas.Top="285" Width="90" FontSize="72"/>'
        )
        panel_ok = _run_find(gear_page, g_sub, g_uv, ix, fonts={"DG1_Arial": ha})
        self.assertIsNotNone(panel_ok)
        self.assertEqual(panel_ok.gear.font, "Horizon_A")
        self.assertEqual(len({t.tobytes() for t in panel_ok.gear.tiles}), 7)
        self.assertIsNone(_run_find(gear_page, g_sub, g_uv, ix, fonts={"DG1_Arial": dg1_raw}))

        # 2. Live right-aligned {Binding Speed} with FontFamily="DG1_Arial" -> renders via Horizon_A.
        s_xy = np.array([[470.0, 385.0], [670.0, 385.0], [670.0, 455.0], [470.0, 455.0]], dtype=float)
        s_sec, s_sub, s_uv = _make_mesh(s_xy, ix)
        speed_page = _page(
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="475" Canvas.Top="395" Width="180" FontSize="44"/>',
            resources='<f:DigitalGaugeConfig x:Key="Cfg" UseMPH="False"/>',
        )
        s_panel = _run_find(speed_page, s_sub, s_uv, ix, fonts={"DG1_Arial": ha})
        self.assertIsNotNone(s_panel)
        self.assertIsNotNone(s_panel.speed)
        self.assertEqual(s_panel.speed.font, "Horizon_A")
        self.assertFalse(s_panel.speed.use_mph)
        self.assertEqual(s_panel.provides({"dash": s_sec}), ("speed",))

    def test_horizon_a_accent_min_top_em_is_conservatively_guarded(self):
        # Crop y is [280, 380]. A literal accented FastTextBlock at Canvas.Top=381 with FontSize=60
        # extends up to 381 - 0.042 * 60 = 378.5 < 380 -> must NOT be culled as below-crop!
        ha_acc = _horizon_a_font(include_accent=True)
        xy = np.array([[580.0, 280.0], [700.0, 280.0], [700.0, 380.0], [580.0, 380.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        gear = (
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="595" Canvas.Top="285" Width="90" FontSize="72"/>'
        )
        near_accent = (
            '<f:FastTextBlock x:Name="Accent" Text="ÅÅ" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="595" Canvas.Top="381" Width="90" FontSize="60"/>'
        )
        far_accent = near_accent.replace('Canvas.Top="381"', 'Canvas.Top="390"')
        near = _run_find(_page(gear + near_accent), sub, uv, ix, fonts={"DG1_Arial": ha_acc})
        far = _run_find(_page(gear + far_accent), sub, uv, ix, fonts={"DG1_Arial": ha_acc})
        # Part 9D paints both glyphs. Only the near accents reach the bottom of the crop.
        self.assertTrue(near.gear.tiles[0][-3:].any())
        self.assertFalse(far.gear.tiles[0][-3:].any())


class TransparentCanvasZeroInitTests(unittest.TestCase):
    def test_transparent_root_zero_inits_before_bg_merged_and_partial_layers(self):
        ha = _horizon_a_font()
        xy = np.array([[580.0, 280.0], [700.0, 280.0], [700.0, 380.0], [580.0, 380.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        # Premultiplied RGBA8 BG_merged with half-alpha background (rgb=(20, 40, 60), a=128) over zero-init (0,0,0).
        bg_img = np.full((128, 128, 4), (20, 40, 60, 128), dtype=np.uint8)
        children = (
            '<Image x:Name="BG_merged" Source="game:/media/cars/TEST/UI/bg.png" Stretch="Fill" '
            'Canvas.Left="576" Canvas.Top="276" Width="128" Height="128"/>'
            '<Canvas x:Name="Nested" Background="Transparent">'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="595" Canvas.Top="285" Width="90" FontSize="72"/>'
            "</Canvas>"
        )
        for root_bg in ("Transparent", "#00000000", None):
            panel = _run_find(
                _page(children, background=root_bg), sub, uv, ix, fonts={"DG1_Arial": ha}, images={"bg": bg_img}
            )
            self.assertIsNotNone(panel, f"root_bg={root_bg!r}")
            self.assertEqual(panel.gear.font, "Horizon_A")
            # Corner pixel (outside glyph) equals premultiplied (20, 40, 60) over (0, 0, 0), not overwritten by Nested.
            np.testing.assert_array_equal(panel.gear.tiles[0][0, 0], [20, 40, 60])

    def test_transparent_root_with_direct_text_and_partial_rect(self):
        ha = _horizon_a_font()
        xy = np.array([[580.0, 280.0], [700.0, 280.0], [700.0, 380.0], [580.0, 380.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        children = (
            '<Rectangle x:Name="Partial" Fill="#FF102030" Canvas.Left="580" Canvas.Top="280" Width="40" Height="40" Opacity="0.5"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="595" Canvas.Top="285" Width="90" FontSize="72"/>'
        )
        panel = _run_find(_page(children, background="Transparent"), sub, uv, ix, fonts={"DG1_Arial": ha})
        self.assertIsNotNone(panel)
        # Inside partial rect: 0.5 * (16, 32, 48) over (0, 0, 0) = (8, 16, 24); outside partial rect: (0, 0, 0).
        np.testing.assert_array_equal(panel.gear.tiles[0][2, 2], [8, 16, 24])
        np.testing.assert_array_equal(panel.gear.tiles[0][-1, -1], [0, 0, 0])


class NonDsfTextSkipTests(unittest.TestCase):
    def setUp(self):
        self.ha = _horizon_a_font()
        self.fonts = {"DG1_Arial": self.ha, "Horizon_A": self.ha}

    def test_gear_island_skips_disjoint_non_dsf_bindings_and_rejects_overlap(self):
        # Island covers x=[500, 740], y=[260, 430]. Gear sits at y=[285..350]; non-DSF bindings sit at y=380..410.
        xy = np.array([[500.0, 260.0], [740.0, 260.0], [740.0, 430.0], [500.0, 430.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        gear = (
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="575" Canvas.Top="285" Width="90" FontSize="60"/>'
        )
        disjoint_non_dsf = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="510" Canvas.Top="385" Width="100" FontSize="20"/>'
            '<f:FastTextBlock x:Name="Trip" Text="{Binding TripMeter}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="620" Canvas.Top="385" Width="100" FontSize="20"/>'
            '<f:FastTextBlock x:Name="Clk" Text="{Binding Time}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="510" Canvas.Top="262" Width="80" FontSize="18"/>'
            '<f:FastTextBlock x:Name="Lap" Text="{Binding CurLapTime}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="510" Canvas.Top="406" Width="120" FontSize="16"/>'
        )
        panel = _run_find(_page(gear + disjoint_non_dsf), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        self.assertEqual(len({t.tobytes() for t in panel.gear.tiles}), 7)

        # Overlapping Odometer right on top of Text_Gear must be rejected.
        overlap_odo = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="560" Canvas.Top="295" Width="100" FontSize="24"/>'
        )
        self.assertIsNone(_run_find(_page(gear + overlap_odo), sub, uv, ix, fonts=self.fonts))

        # Unrecognized / non-registered binding on-crop must NEVER be skipped.
        unknown_text = (
            '<f:FastTextBlock x:Name="Unk" Text="{Binding UnknownChannel}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="510" Canvas.Top="385" Width="100" FontSize="20"/>'
        )
        self.assertIsNone(_run_find(_page(gear + unknown_text), sub, uv, ix, fonts=self.fonts))

        # Storyboard-targeted non-DSF text must NEVER be skipped.
        sb = (
            '<Storyboard x:Key="Anim">'
            '<DoubleAnimation Storyboard.TargetName="Odo" Storyboard.TargetProperty="(UIElement.Opacity)" To="1"/>'
            "</Storyboard>"
        )
        sb_ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Anim}"/>'
        self.assertIsNone(
            _run_find(_page(gear + disjoint_non_dsf + sb_ctrl, resources=sb), sub, uv, ix, fonts=self.fonts)
        )

    def test_speed_island_skips_disjoint_non_dsf_and_rejects_digit_slot_overlap(self):
        # Island x=[520, 740], y=[240, 520]; Speed at x=[560..660], y=[340..380].
        xy = np.array([[520.0, 240.0], [740.0, 240.0], [740.0, 520.0], [520.0, 520.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        cfg = '<f:DigitalGaugeConfig x:Key="Cfg" UseMPH="False"/>'
        speed = (
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="540" Canvas.Top="340" Width="120" FontSize="40"/>'
        )
        disjoint = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Left" Canvas.Left="530" Canvas.Top="440" Width="120" FontSize="22"/>'
            '<f:FastTextBlock x:Name="Temp" Text="{Binding ExternalTemp}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="620" Canvas.Top="480" Width="100" FontSize="24"/>'
        )
        panel = _run_find(_page(speed + disjoint, resources=cfg), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed)
        self.assertEqual(panel.speed.font, "Horizon_A")

        # Non-DSF text overlapping the live speed digit slots must be rejected.
        overlap = (
            '<f:FastTextBlock x:Name="Temp" Text="{Binding ExternalTemp}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="580" Canvas.Top="345" Width="100" FontSize="24"/>'
        )
        self.assertIsNone(_run_find(_page(speed + overlap, resources=cfg), sub, uv, ix, fonts=self.fonts))

    def test_analog_gear_island_skips_disjoint_non_dsf_and_rejects_diff_overlap(self):
        xy = np.array([[440.0, 200.0], [720.0, 200.0], [720.0, 440.0], [440.0, 440.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        res_xml = """
        <f:DigitalGaugeConfig x:Key="Cfg" MinGear="-1" MaxGear="6"/>
        <Storyboard x:Key="GearAnim">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Ind_R" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="Visible"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.15" Value="Hidden"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Ind_D" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="Hidden"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.15" Value="Visible"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        """
        base = (
            '<Rectangle x:Name="Ind_R" Fill="#FFFF0000" Canvas.Left="500" Canvas.Top="240" Width="40" Height="40"/>'
            '<Rectangle x:Name="Ind_D" Fill="#FF00FF00" Canvas.Left="560" Canvas.Top="240" Width="40" Height="40" Visibility="Hidden"/>'
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource GearAnim}"/>'
        )
        disjoint = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="460" Canvas.Top="360" Width="180" FontSize="24"/>'
        )
        panel = _run_find(
            _page(base + disjoint, resources=res_xml, background="Transparent"), sub, uv, ix, fonts=self.fonts
        )
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "AnalogGear")

        # Odometer directly over the live changing indicator box [500..600, 240..280] must be rejected.
        overlap = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="480" Canvas.Top="245" Width="120" FontSize="24"/>'
        )
        self.assertIsNone(
            _run_find(_page(base + overlap, resources=res_xml, background="Transparent"), sub, uv, ix, fonts=self.fonts)
        )

    def test_analog_speed_annular_needle_allows_outer_and_inner_hole_text_rejects_annulus_hit(self):
        # Island x=[100, 520], y=[160, 560]; needle pivoted at (310, 360) with opaque tip at r in [90, 120].
        xy = np.array([[100.0, 160.0], [520.0, 160.0], [520.0, 560.0], [100.0, 560.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        needle_spr = np.zeros((120, 16, 4), dtype=np.uint8)
        # RenderTransformOrigin=(0.5, 1.0) puts pivot at y=120; opaque pixels at rows 0..30 => r in [90, 120].
        needle_spr[0:30, 6:10] = (255, 40, 40, 255)
        res_xml = """
        <f:DigitalGaugeConfig x:Key="Cfg" MaxSpeed="100"/>
        <Storyboard x:Key="SpdAnim">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="SpdNeedle"
              Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[0].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        needle_node = (
            '<Image x:Name="SpdNeedle" Source="game:/media/cars/TEST/UI/needle.png" Stretch="Fill" '
            'Canvas.Left="302" Canvas.Top="240" Width="16" Height="120" RenderTransformOrigin="0.5,1.0">'
            '<Image.RenderTransform><TransformGroup><RotateTransform Angle="0"/></TransformGroup></Image.RenderTransform>'
            "</Image>"
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpdAnim}"/>'
        )
        # Inner-hole Odometer (centered near pivot (310, 360), max radius < 90) + outer Clock (y=170..195 < 240).
        inner_and_outer = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="265" Canvas.Top="355" Width="90" FontSize="14"/>'
            '<f:FastTextBlock x:Name="Clk" Text="{Binding Time}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="380" Canvas.Top="170" Width="100" FontSize="22"/>'
        )
        panel = _run_find(
            _page(needle_node + inner_and_outer, resources=res_xml, background="Transparent"),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle": needle_spr},
        )
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed_needle)

        # Clock crossing the swept annulus r in [90, 120] (at y=250, x=280..360 => r ~ 110) must be rejected.
        annulus_hit = (
            '<f:FastTextBlock x:Name="Clk" Text="{Binding Time}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="260" Canvas.Top="250" Width="100" FontSize="22"/>'
        )
        self.assertIsNone(
            _run_find(
                _page(needle_node + annulus_hit, resources=res_xml, background="Transparent"),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle": needle_spr},
            )
        )

    def test_animated_descendant_transform_and_unqualified_name_rejected(self):
        xy = np.array([[520.0, 260.0], [660.0, 260.0], [660.0, 420.0], [520.0, 420.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        gear_xml = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource GrowSb}"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="560" Canvas.Top="280" Width="60" FontSize="44"/>'
        )
        sb_grow = """
        <Storyboard x:Key="GrowSb">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Grow" Storyboard.TargetProperty="ScaleY">
            <LinearDoubleKeyFrame KeyTime="0" Value="1"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="10"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        # 1. Animated descendant <ScaleTransform x:Name="Grow"/> (on-crop disjoint AND off-crop) must reject.
        for top in (370, 500):
            odo_xname = (
                f'<f:FastTextBlock Text="{{Binding Odometer}}" FontFamily="DG1_Arial" '
                f'Foreground="White" TextAlignment="Right" Canvas.Left="525" Canvas.Top="{top}" '
                f'Width="130" FontSize="18" RenderTransformOrigin="0.5,0.5">'
                "<f:FastTextBlock.RenderTransform>"
                '<ScaleTransform x:Name="Grow" ScaleX="1" ScaleY="1"/>'
                "</f:FastTextBlock.RenderTransform>"
                "</f:FastTextBlock>"
            )
            self.assertIsNone(_run_find(_page(gear_xml + odo_xname, resources=sb_grow), sub, uv, ix, fonts=self.fonts))

        # 2. Animated descendant with unqualified Name="Grow" must also reject.
        odo_unqual_desc = (
            '<f:FastTextBlock Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="525" Canvas.Top="370" '
            'Width="130" FontSize="18" RenderTransformOrigin="0.5,0.5">'
            "<f:FastTextBlock.RenderTransform>"
            '<ScaleTransform Name="Grow" ScaleX="1" ScaleY="1"/>'
            "</f:FastTextBlock.RenderTransform>"
            "</f:FastTextBlock>"
        )
        self.assertIsNone(
            _run_find(_page(gear_xml + odo_unqual_desc, resources=sb_grow), sub, uv, ix, fonts=self.fonts)
        )

        # 3. Unqualified Name="Grow" directly on FastTextBlock targeted by storyboard must reject.
        odo_unqual_self = (
            '<f:FastTextBlock Name="Grow" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="525" Canvas.Top="370" Width="130" FontSize="18"/>'
        )
        self.assertIsNone(
            _run_find(_page(gear_xml + odo_unqual_self, resources=sb_grow), sub, uv, ix, fonts=self.fonts)
        )

        # 4. Initially transparent Opacity="0" with unqualified Name="Odo" animated 0->1 by a StoryboardController
        #    must NOT be skipped at _eval_leaf_visibility before _eval_text rejects it.
        sb_op = """
        <Storyboard x:Key="OdoFade">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Odo" Storyboard.TargetProperty="(UIElement.Opacity)">
            <LinearDoubleKeyFrame KeyTime="0" Value="0"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="1"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        odo_fade = (
            '<f:FastTextBlock Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" Opacity="0" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="525" Canvas.Top="370" Width="130" FontSize="18"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource OdoFade}"/>'
        )
        self.assertIsNone(_run_find(_page(gear_xml + odo_fade, resources=sb_op), sub, uv, ix, fonts=self.fonts))

        # 5. Enclosing Canvas with unqualified Name="Wrap" animated into the gear crop (both Visible and Hidden
        #    initially so both _eval_node and _subtree_outside_crop paths are exercised) must reject.
        sb_wrap = """
        <Storyboard x:Key="WrapSlide">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Wrap" Storyboard.TargetProperty="(Canvas.Top)">
            <LinearDoubleKeyFrame KeyTime="0" Value="500"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="280"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        for vis in ("Visible", "Hidden"):
            wrap_xml = (
                f'<Canvas Name="Wrap" Canvas.Left="525" Canvas.Top="500" Visibility="{vis}">'
                '<f:FastTextBlock Text="{Binding Odometer}" FontFamily="DG1_Arial" '
                'Foreground="White" TextAlignment="Right" Canvas.Left="0" Canvas.Top="0" Width="130" FontSize="18"/>'
                "</Canvas>"
                '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource WrapSlide}"/>'
            )
            self.assertIsNone(
                _run_find(_page(gear_xml + wrap_xml, resources=sb_wrap), sub, uv, ix, fonts=self.fonts), vis
            )

    def test_dg2_lcd_fallback_glyph_bounds_and_missing_glyph_fail_closed(self):
        # Build DG2_LCD (only 23 glyphs: lacks °, +, C, F; max_bot = 0.851 - 0.04 = 0.811 em)
        # with fontsettings.xml fallback="Horizon_A" whose 'C' extends down to bot = 0.878 - (-0.052) = 0.930 em
        # and has wider advance 0.72 em.
        dg2_chars = list("0123456789R.,:- /DNP")
        dg2_glyphs: dict[str, tuple[float, np.ndarray]] = {}
        for idx, ch in enumerate(dg2_chars):
            x0 = 0.54 + 0.02 * (idx % 5)
            tri_a = np.array([[x0, 0.04, 0.0, 1.0], [x0 + 0.14, 0.04, 0.0, 1.0], [x0 + 0.14, 0.72, 0.0, 1.0]])
            tri_b = np.array([[x0, 0.04, 0.0, 1.0], [x0 + 0.14, 0.72, 0.0, 1.0], [x0, 0.72, 0.0, 1.0]])
            dg2_glyphs[ch] = (0.525, np.stack([tri_a, tri_b]))
        ha_glyphs = _horizon_a_glyphs()
        # Give Horizon_A's 'C' a deeper bottom (y=-0.052 -> bot = 0.878418 - (-0.052) = 0.9304 em) and wide advance 0.72.
        deep_c = np.stack(
            [
                np.array([[0.55, -0.052, 0.0, 1.0], [0.95, -0.052, 0.0, 1.0], [0.95, 0.72, 0.0, 1.0]]),
                np.array([[0.55, -0.052, 0.0, 1.0], [0.95, 0.72, 0.0, 1.0], [0.55, 0.72, 0.0, 1.0]]),
            ]
        )
        ha_glyphs["C"] = (0.72, deep_c)
        xml = """<FontSettings><FontIncludes>
          <Include lang="*">
            <FontName name="Horizon_A" fileName="Horizon_A.vfont" default="true" preload="true"/>
          </Include>
          <Include lang="default">
            <FontName name="DG2_LCD" fileName="DG2_LCD-BOLD.vfont" fallback="Horizon_A" preload="true"/>
          </Include>
        </FontIncludes></FontSettings>"""
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "Fonts.zip"
            with ZipFile(zpath, "w") as zf:
                zf.writestr("fontsettings.xml", xml)
                h_a, p_a = _pack_vfont("Horizon_A", ha_glyphs)
                zf.writestr("Horizon_A.vfont", h_a)
                zf.writestr("Horizon_A.vfont0", p_a)
                h_d, p_d = _pack_vfont("DG2_LCD", dg2_glyphs, ascent=0.851)
                zf.writestr("DG2_LCD-BOLD.vfont", h_d)
                zf.writestr("DG2_LCD-BOLD.vfont0", p_d)
            res._load_dg_fonts.cache_clear()
            renderable, all_fonts = res._load_dg_fonts(zpath)
            res._load_dg_fonts.cache_clear()

        dg2 = renderable["DG2_LCD"]
        self.assertIsNotNone(dg2.fallback)
        self.assertEqual(dg2.fallback.family, "Horizon_A")
        # Vertical bound for ExternalTemp must reflect Horizon_A fallback's deeper 'C' (~0.930 em), not DG2_LCD (0.811 em).
        _, max_bot = fh4_canvas._font_y_bounds_em(dg2, "{Binding ExternalTemp}")
        self.assertGreater(max_bot, 0.92)
        # Horizontal span must include Horizon_A fallback's 0.72 em 'C' advance, not just DG2_LCD's 0.525 em.
        span = fh4_canvas._bounded_text_span("{Binding ExternalTemp}", dg2, 100.0)
        self.assertIsNotNone(span)
        self.assertAlmostEqual(span, 6 * 0.72 * 100.0, places=2)

        # Without a declared fallback, missing °/C/F on a full-digit DG2_LCD font must FAIL CLOSED (never drop missing glyphs).
        dg2_no_fb = gauges._Font("DG2_LCD", dg2.ascent, dg2.glyphs, set(), fallback=None)
        self.assertIsNone(fh4_canvas._bounded_text_span("{Binding ExternalTemp}", dg2_no_fb, 100.0))
        self.assertEqual(
            fh4_canvas._font_y_bounds_em(dg2_no_fb, "{Binding ExternalTemp}"),
            (res._DG_MIN_TOP_EM, res._DG_MAX_BOT_EM),
        )

        # End-to-end check: ExternalTemp placed above Text_Gear so DG2_LCD's own 0.811 em bottom would clear
        # Text_Gear + 4 BC3 texels, but Horizon_A fallback's 0.930 em 'C' enters the BC3-padded gear box -> rejected.
        xy = np.array([[500.0, 220.0], [700.0, 220.0], [700.0, 420.0], [500.0, 420.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        # Tight-sliced Gear runs at scale = 1.0 -> cut_box.y0 = 305.24 - 1.0 = 304.24 -> BC3-padded top = 300.24.
        # ExternalTemp at Top=245, sz=64: DG2_LCD bot = 245 + 64*0.811 = 296.9 (< 300.24),
        # while Horizon_A fallback 'C' bot = 245 + 64*0.9304 = 304.55 (> 300.24 -> MUST REJECT!).
        gear_xml = (
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG2_LCD" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="570" Canvas.Top="300" Width="60" FontSize="40"/>'
        )
        temp_hit = (
            '<f:FastTextBlock x:Name="Text_Temp" Text="{Binding ExternalTemp}" FontFamily="DG2_LCD" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="520" Canvas.Top="245" Width="160" FontSize="64"/>'
        )
        self.assertIsNone(_run_find(_page(gear_xml + temp_hit), sub, uv, ix, fonts=all_fonts))
        # Moving ExternalTemp up by 6 px (Top=239 -> fallback bot = 298.55 < 300.24) clears the BC3-padded box -> accepted.
        temp_clear = temp_hit.replace('Canvas.Top="245"', 'Canvas.Top="239"')
        self.assertIsNotNone(_run_find(_page(gear_xml + temp_clear), sub, uv, ix, fonts=all_fonts))

    def test_skipped_non_dsf_text_enforces_bc3_4px_block_isolation(self):
        # Tight-sliced Gear on a 170 px island runs at scale = 1.0 -> 4 atlas texels = 4.0 canvas px.
        xy = np.array([[500.0, 230.0], [700.0, 230.0], [700.0, 400.0], [500.0, 400.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub, uv = _make_mesh(xy, ix)
        gear_xml = (
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="570" Canvas.Top="250" Width="60" FontSize="44"/>'
        )
        # Gear glyph bottom = 250 + 44*(0.8784 - 0.04) = 286.89 -> cut_box.y1 = 287.89 -> BC3-padded bottom = 291.89.
        # Odometer digit glyphs in _horizon_a_glyphs have y_max = 0.34 -> top = Canvas.Top + 24*(0.8784 - 0.34) = Top + 12.92.
        # At Top=277: glyph top = 289.92 (< 291.89 -> shares BC3 block -> REJECT!).
        odo_too_close = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="520" Canvas.Top="277" Width="160" FontSize="24"/>'
        )
        self.assertIsNone(_run_find(_page(gear_xml + odo_too_close), sub, uv, ix, fonts=self.fonts))
        # At Top=284: glyph top = 296.92 (> 291.89 -> >= 4 BC3 texels clear -> ACCEPT!).
        odo_bc3_clear = odo_too_close.replace('Canvas.Top="277"', 'Canvas.Top="284"')
        self.assertIsNotNone(_run_find(_page(gear_xml + odo_bc3_clear), sub, uv, ix, fonts=self.fonts))


if __name__ == "__main__":
    unittest.main()
