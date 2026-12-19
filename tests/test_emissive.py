"""Things that glow or are too bright on converted cars: paint past the knee, livery decal
slots drawn from the car atlases."""

from __future__ import annotations

import unittest

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert import paint


class PaintBrightness(unittest.TestCase):
    def test_yellow_stops_at_the_knee(self):
        # FH1 S5S Raptor: #ffbf19 metallic. It glowed when the swatch went in as the albedo
        # (1.0, 0.52, 0.01); the albedo that shows it stops at the knee (0.3 for a saturated
        # colour), where the median sunlit panel is as bright as the screen shows it.
        a = np.array(paint.shade(paint.ForzaColour(1, (0xFF, 0xBF, 0x19), True, "Yellow"))["g_vec3TintColour2"][:3])
        self.assertLessEqual(a.max(), paint.knee(a) + 2e-3)
        self.assertGreater(a[1] / a[0], 0.5)  # still yellow, not orange


class LiveryDecals(unittest.TestCase):
    def test_livery_badge_skipped(self):
        self.assertEqual(fm.classify("liveryBadge")[0], fm.SKIP)
        # cockpit carbins: a bonnet section (outside) and a cabin section
        self.assertEqual(fm.classify_cockpit("liveryBadge", "hooda")[0], fm.SKIP)
        self.assertEqual(fm.classify_cockpit("liveryBadge", "interior")[0], fm.SKIP)
        # other badges still sample their atlases
        self.assertEqual(fm.classify("badge"), (fm.TEXTURED, fm.NODAMAGE))
        self.assertEqual(fm.classify_cockpit("badge", "interior"), (fm.TEXTURED, fm.INTERIOR))


if __name__ == "__main__":
    unittest.main()
