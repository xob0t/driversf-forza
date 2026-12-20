"""Independent panel allocation and ownership with synthetic data."""

import unittest
from dataclasses import replace
from types import SimpleNamespace

from dsfforza.convert.damage.independent import PanelGroup, validate_groups
from dsfforza.formats.panel_animation import Key, Track

_KEYS = (Key(0, 0, 0, 0), Key(0, 0, 0, 1))
_SPEED = Track(1, _KEYS, _KEYS, b"opaque")
_GROUP = PanelGroup(("blade",), (0, 1, -2), (_SPEED,))


class IndependentPanels(unittest.TestCase):
    def test_exact_section_ownership(self):
        body = [SimpleNamespace(name=name) for name in ("blade", "base", "arm")]
        arm = replace(_GROUP, sections=("arm", "base"), tracks=(_SPEED, replace(_SPEED, kind=0)))
        validate_groups((_GROUP, arm), body)
        for bad in (
            _GROUP,
            replace(arm, sections=()),
            replace(arm, sections=("Arm",)),
            replace(arm, sections=("base", "base")),
            replace(arm, tracks=()),
            replace(arm, tracks=(replace(_SPEED, kind=4),)),
            replace(arm, pivot=(0, float("nan"), 0)),
        ):
            with self.assertRaises(ValueError):
                validate_groups((_GROUP, bad), body)
        with self.assertRaises(ValueError):
            validate_groups((_GROUP,), body + body)
