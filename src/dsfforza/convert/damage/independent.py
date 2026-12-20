"""Bind rigid groups identified by the source animation reader to DSF panels."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from dsfforza.formats import panel_animation


@dataclass(frozen=True)
class PanelGroup:
    """One rigid motion across all LODs. Names match car.body exactly.
    The pivot is in placed vehicle metres. Tracks are relative to that pivot.
    """

    sections: tuple[str, ...]
    pivot: tuple[float, float, float]
    tracks: tuple[panel_animation.Track, ...]


def validate_groups(groups: tuple[PanelGroup, ...], body) -> None:
    """Reject ambiguous ownership before touching any donor or assignment cache."""
    available = Counter(s.name for s in body)
    used = set()
    for group in groups:
        if not group.sections or len(group.pivot) != 3 or not all(map(math.isfinite, group.pivot)):
            raise ValueError("empty panel group or invalid pivot")
        # Speed alone or speed and air brake. Other triggers have different
        # controllers and are outside this path (research/panel-playback.md).
        if tuple(t.kind for t in group.tracks) not in ((1,), (1, 0)):
            raise ValueError("unsupported panel tracks")
        for name in group.sections:
            if available[name] != 1 or name in used:
                raise ValueError(f"missing or ambiguous panel section {name!r}")
            used.add(name)
