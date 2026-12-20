"""Join stock car animation XML, Granny models/tracks and indexed carbin draws.

Source evidence only. Event conditions are metadata, never DSF triggers.
"""

from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.formats import carbin, forza_gr2


@dataclass(frozen=True)
class Clip:
    name: str
    root: str
    start: float
    end: float
    in_race: bool


def read_clips(xml: bytes) -> list[Clip]:
    clips = []
    for element in ET.fromstring(xml).iter():
        if element.tag.casefold() != "animation":
            continue
        a = {k.casefold(): v for k, v in element.attrib.items()}
        race = a.get("inrace", "").casefold() in ("true", "1")
        clips.append(Clip(a["triggername"], a["rootbone"], float(a["starttime"]), float(a["endtime"]), race))
    return clips


@dataclass
class Event:
    kind: str
    attributes: dict[str, str]
    children: list["Event"]

    def names(self):
        if "animationname" in self.attributes:
            yield self.attributes["animationname"]
        for child in self.children:
            yield from child.names()


def read_events(xml: bytes) -> list[Event]:
    """Keep condition nesting, including PhysicsPart -> Slider -> Input."""

    def node(element):
        return Event(
            element.tag.casefold(), {k.casefold(): v for k, v in element.attrib.items()}, [node(e) for e in element]
        )

    root = node(ET.fromstring(xml))
    if root.kind != "caranimationevents":
        raise ValueError("expected CarAnimationEvents")
    return root.children


@dataclass
class Draw:
    mesh: str
    section_index: int
    lod: int
    vertices: np.ndarray
    triangles: int


def draws(model: forza_gr2.Model, sections: list[carbin.Section]) -> list[Draw]:
    """The exact indexed subsets of sections sharing a rigid model mesh name.

    A GR2 *_LOD0 mesh names a carbin section, not the LODs it contains.
    Only the index buffers establish those. No prefix, side or proximity guesses.
    """
    names = {m.casefold().removesuffix("_lod0"): m for m in model.meshes}
    if len(names) != len(model.meshes):
        raise ValueError("ambiguous mesh stems")
    result = []
    for i, section in enumerate(sections):
        mesh = names.get(section.name.casefold())
        if mesh is None:
            continue
        groups = {}
        for sub in section.subsections:
            tri = sub.tri_array()
            if len(tri):
                if tri.min() < 0 or tri.max() >= len(section.vertices_for(sub)):
                    raise ValueError(f"{section.name}: vertex index outside LOD {sub.lod} pool")
                groups.setdefault(sub.lod, []).append(tri)
        for lod, arrays in sorted(groups.items()):
            triangles = np.concatenate(arrays)
            result.append(Draw(mesh, i, lod, np.unique(triangles), len(triangles)))
    return result


@dataclass
class Source:
    clips: list[Clip]
    events: list[Event]
    models: dict[str, forza_gr2.Model]
    animation: forza_gr2.Animation

    def sample(self, clip: Clip, phase: float) -> dict[str, np.ndarray]:
        """Bind-to-pose matrices by mesh. Phase 0..1 covers the XML time range."""
        if not clip.in_race or clip not in self.clips or not 0 <= phase <= 1:
            raise ValueError("expected an in-race clip and phase in [0,1]")
        time = clip.start + phase * (clip.end - clip.start)
        model = self.models[clip.root]
        return model.deltas(self.animation.groups[clip.root], time)


def read(attribs: bytes, events: bytes, skeleton: bytes, animation: bytes) -> Source:
    clips = [c for c in read_clips(attribs) if c.in_race]
    parts = read_events(events)
    models = forza_gr2.read_models(skeleton)
    anim = forza_gr2.read_animation(animation)
    if models.keys() != anim.groups.keys():
        raise ValueError("GR2 model and track groups disagree")
    for root, model in models.items():
        if not np.array_equal(model.basis, anim.basis) or {b.name for b in model.bones} != anim.groups[root].keys():
            raise ValueError(f"GR2 basis or track names disagree for {root}")
    names = {c.name for c in clips}
    if any(n not in names for part in parts for n in part.names()):
        raise ValueError("event without in-race clip")
    for clip in clips:
        if clip.root not in models or not 0 <= clip.start <= clip.end:
            raise ValueError(f"bad clip {clip.name}")
    return Source(clips, parts, models, anim)
