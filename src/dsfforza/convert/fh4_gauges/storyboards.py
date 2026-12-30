"""XAML storyboard parsing, startup states, animated properties and tach opacity curves."""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from xml.etree import ElementTree as ET

from dsfforza.convert.fh4_gauges import wipe
from dsfforza.convert.fh4_gauges.resources import _LOCAL, _NAME, _TARGET_REF, _UI, _X

_OPACITY_PROPS = frozenset({"(UIElement.Opacity)", "Opacity"})
_VISIBILITY_PROPS = frozenset({"(UIElement.Visibility)", "Visibility"})
_VIS_OR_OPACITY_PROPS = _OPACITY_PROPS | _VISIBILITY_PROPS
_CANVAS_POS_PROPS = {
    "(Canvas.Top)": "Canvas.Top",
    "Canvas.Top": "Canvas.Top",
    "(Canvas.Left)": "Canvas.Left",
    "Canvas.Left": "Canvas.Left",
}
_IS_ENABLED_PROPS = frozenset({"(UIElement.IsEnabled)", "IsEnabled"})
_IS_ENABLED_TRACK_TAGS = frozenset(
    {
        f"{_UI}BooleanAnimationUsingKeyFrames",
        f"{_UI}ObjectAnimationUsingKeyFrames",
        f"{_UI}BooleanAnimation",
    }
)
_RECT_ALLOWED_CHILDREN = frozenset(
    {
        f"{_UI}Rectangle.RenderTransform",
        f"{_UI}Rectangle.Fill",
    }
)
_TRIGGER_OR_TEMPLATE_TAGS = frozenset({"Trigger", "DataTrigger", "MultiTrigger", "MultiDataTrigger", "ControlTemplate"})
_UNSAFE_BINDING_TAGS = frozenset({"MultiBinding", "PriorityBinding", "TemplateBinding", "RelativeSource"})
_RECT_STYLE_TYPES = ("Rectangle", "Shape", "FrameworkElement", "UIElement", "Visual", "DependencyObject")
_RESOURCE_REF = re.compile(r"(?:Static|Dynamic)Resource\s+([^}]+)")
_VIS_TRIGGER_SENTINEL = "\x00vis_triggers"
_FUEL_TG_RE = re.compile(r"\(UIElement\.RenderTransform\)\.\(TransformGroup\.Children\)\[(\d+)\]\.\(([^)]+)\)")
_FUEL_TG_PROPS = {
    "ScaleTransform.ScaleX": ("sx", "ScaleTransform"),
    "ScaleTransform.ScaleY": ("sy", "ScaleTransform"),
    "RotateTransform.Angle": ("rot", "RotateTransform"),
    "TranslateTransform.X": ("tx", "TranslateTransform"),
    "TranslateTransform.Y": ("ty", "TranslateTransform"),
}
_FUEL_TG_NODE_TAGS = frozenset({"Rectangle", "Image", "Canvas"})
_EMPTY_FUEL_T1: Mapping[str, Mapping[str, str | float]] = MappingProxyType({})
_VIS_VALUES = {
    "Visible": "Visible",
    "Hidden": "Hidden",
    "Collapsed": "Collapsed",
    "{x:Static Visibility.Visible}": "Visible",
    "{x:Static Visibility.Hidden}": "Hidden",
    "{x:Static Visibility.Collapsed}": "Collapsed",
}


@dataclass(frozen=True)
class _AnalogGearPlan:
    sb_key: str
    min_gear: int
    max_gear: int
    # target_name -> prop_key ("vis" | "op" | "tx" | "ty") -> sorted tuple of (t, value, is_discrete)
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]]

    def seek_pct(self, gear: int) -> float:
        return min(1.0, max(0.0, (gear - self.min_gear) / (self.max_gear - self.min_gear)))

    def eval_visibility(self, target: str, t: float, base: str) -> str:
        kfs = self.tracks.get(target, {}).get("vis")
        if not kfs:
            return base
        val = base
        for kt, kv, _ in kfs:
            if kt <= t + 1e-12:
                val = str(kv)
            else:
                break
        return val

    def eval_double(self, target: str, prop: str, t: float, base: float) -> float:
        kfs = self.tracks.get(target, {}).get(prop)
        if not kfs:
            return base
        t0, v0, d0 = kfs[0]
        if t < t0:
            if d0 or t0 <= 0.0:
                return base
            return base + (t / t0) * (float(v0) - base)
        for i in range(len(kfs) - 1):
            ti, vi, _ = kfs[i]
            tj, vj, dj = kfs[i + 1]
            if ti <= t < tj:
                if dj or tj <= ti:
                    return float(vi)
                return float(vi) + ((t - ti) / (tj - ti)) * (float(vj) - float(vi))
        return float(kfs[-1][1])


def _parse_keytime_any(raw: str | None) -> float | None:
    if not raw:
        return None
    parts = raw.strip().split(":")
    try:
        if len(parts) == 1:
            sec = float(parts[0])
        elif len(parts) == 3:
            sec = float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
        else:
            return None
    except ValueError:
        return None
    return sec if math.isfinite(sec) and sec >= 0.0 else None


def _parse_keytime(raw: str | None) -> float | None:
    sec = _parse_keytime_any(raw)
    return sec if sec is not None and sec <= 1.0 else None


def _parse_vis_keyframe(kf: ET.Element, *, any_time: bool = False) -> tuple[float, str, bool] | None:
    if kf.tag.split("}")[-1] != "DiscreteObjectKeyFrame" or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = (_parse_keytime_any if any_time else _parse_keytime)(kf.get("KeyTime"))
    if kt is None:
        return None
    raw = kf.get("Value")
    if raw is None:
        if len(kf) != 1 or not kf[0].tag.endswith("DiscreteObjectKeyFrame.Value") or len(kf[0]) != 1:
            return None
        inner = kf[0][0]
        if inner.tag.split("}")[-1] != "Visibility" or len(inner) > 0:
            return None
        raw = (inner.text or "").strip()
    elif len(kf) > 0:
        return None
    val = _VIS_VALUES.get(raw)
    return (kt, val, True) if val is not None else None


def _parse_double_keyframe(
    kf: ET.Element, *, unit_range: bool, any_time: bool = False
) -> tuple[float, float, bool] | None:
    tag = kf.tag.split("}")[-1]
    if tag not in {"LinearDoubleKeyFrame", "EasingDoubleKeyFrame", "DiscreteDoubleKeyFrame"}:
        return None
    if len(kf) > 0 or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = (_parse_keytime_any if any_time else _parse_keytime)(kf.get("KeyTime"))
    if kt is None:
        return None
    try:
        val = float(kf.get("Value", ""))
    except ValueError:
        return None
    if not math.isfinite(val) or (unit_range and not (0.0 <= val <= 1.0)):
        return None
    return (kt, val, tag == "DiscreteDoubleKeyFrame")


def _has_default_timing(elem: ET.Element) -> bool:
    """True when BeginTime is 0 (or omitted), SpeedRatio is 1.0 (or omitted), and FillBehavior is HoldEnd."""
    if "BeginTime" in elem.attrib:
        bt = _parse_keytime(elem.get("BeginTime"))
        if bt is None or bt != 0.0:
            return False
    if "SpeedRatio" in elem.attrib:
        try:
            sr = float(elem.get("SpeedRatio", ""))
        except ValueError:
            return False
        if not math.isfinite(sr) or sr != 1.0:
            return False
    return elem.get("FillBehavior", "HoldEnd") == "HoldEnd"


def _parse_analog_track(track: ET.Element) -> tuple[str, str, tuple[tuple[float, str | float, bool], ...]] | None:
    if (
        not _is_single_play(track)
        or not _has_default_timing(track)
        or "Duration" in track.attrib
        or "By" in track.attrib
        or "EasingFunction" in track.attrib
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    target = next((v for k, v in track.items() if k.endswith("TargetName")), None)
    prop = track.get("Storyboard.TargetProperty", "")
    tag = track.tag.split("}")[-1]
    if not target or not len(track):
        return None
    if tag == "ObjectAnimationUsingKeyFrames" and prop in _VISIBILITY_PROPS:
        prop_key = "vis"
        parsed = [_parse_vis_keyframe(kf) for kf in track]
    elif tag == "DoubleAnimationUsingKeyFrames":
        if prop in _OPACITY_PROPS:
            prop_key, unit_range = "op", True
        elif prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(TranslateTransform.X)"):
            prop_key, unit_range = "tx", False
        elif prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(TranslateTransform.Y)"):
            prop_key, unit_range = "ty", False
        else:
            return None
        parsed = [_parse_double_keyframe(kf, unit_range=unit_range) for kf in track]
    else:
        return None
    if any(p is None for p in parsed):
        return None
    kfs = tuple(p for p in parsed if p is not None)
    if any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return target, prop_key, kfs


def _page_gear_range(page: ET.Element) -> tuple[int, int] | None:
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    lo_raw, hi_raw = cfgs[0].get("MinGear"), cfgs[0].get("MaxGear")
    if lo_raw is None or hi_raw is None:
        return None
    try:
        lo_f, hi_f = float(lo_raw), float(hi_raw)
    except ValueError:
        return None
    if not (math.isfinite(lo_f) and math.isfinite(hi_f) and lo_f.is_integer() and hi_f.is_integer()):
        return None
    lo, hi = int(lo_f), int(hi_f)
    return (lo, hi) if hi > lo else None


def _named_nodes(page: ET.Element) -> dict[str, list[ET.Element]]:
    """Index all elements on `page` by `x:Name` or unqualified `Name`."""
    nodes: dict[str, list[ET.Element]] = {}
    for el in page.iter():
        name = el.get(_NAME) or el.get("Name")
        if name:
            nodes.setdefault(name, []).append(el)
    return nodes


def _is_noop_canvas_pos(track: ET.Element, target: str, prop: str, named_nodes: dict[str, list[ET.Element]]) -> bool:
    """True when a Canvas.Left/Top track stays identically equal to the unique target's explicit static base value."""
    attr = _CANVAS_POS_PROPS.get(prop)
    if attr is None or track.tag not in {f"{_UI}DoubleAnimationUsingKeyFrames", f"{_UI}DoubleAnimation"}:
        return False
    nodes = named_nodes.get(target)
    if not nodes or len(nodes) != 1:
        return False
    raw = nodes[0].get(attr)
    if raw is None:
        return False
    try:
        base = float(raw)
    except ValueError:
        return False
    if not math.isfinite(base):
        return False
    if track.tag == f"{_UI}DoubleAnimationUsingKeyFrames" and any(
        _parse_keytime_any(k.get("KeyTime")) is None for k in track
    ):
        return False
    vals = _track_values(track)
    return vals is not None and all(v == base for v in vals)


def _style_targets_rect_or_enabled(style: ET.Element) -> bool:
    tt = style.get("TargetType", "")
    if not tt or any(kind in tt for kind in _RECT_STYLE_TYPES):
        return True
    return any("IsEnabled" in s.get("Property", "") for s in style.findall(f".//{_UI}Setter"))


def _elem_observes_is_enabled(el: ET.Element, target: str) -> bool:
    ltag = el.tag.split("}")[-1]
    if ltag in _TRIGGER_OR_TEMPLATE_TAGS or ltag in _UNSAFE_BINDING_TAGS:
        return True
    if ltag == "Style" and _style_targets_rect_or_enabled(el):
        return True
    if ltag == "VisualState" and (len(el) > 0 or bool(el.attrib.keys() - {_NAME, "Name"})):
        return True
    text = el.text or ""
    if "IsEnabled" in text or (ltag.endswith(("ElementName", "Reference")) and target in text):
        return True
    for k, v in el.attrib.items():
        if k == "Storyboard.TargetProperty" and el.tag in _IS_ENABLED_TRACK_TAGS and v in _IS_ENABLED_PROPS:
            continue
        if "IsEnabled" in k or "IsEnabled" in v or "RelativeSource" in k or "RelativeSource" in v:
            return True
        if ("ElementName" in k or "ElementName" in v or "Reference" in k or "x:Reference" in v) and target in v:
            return True
    return False


def _page_observes_is_enabled(page: ET.Element, target: str) -> bool:
    """True when any Trigger, Style, VisualState, or Binding on `page` could observe `IsEnabled` on `target`."""
    return any(_elem_observes_is_enabled(el, target) for el in page.iter())


def _is_inert_rect_enabled(
    page: ET.Element, track: ET.Element, target: str, prop: str, named_nodes: dict[str, list[ET.Element]]
) -> bool:
    """True when an IsEnabled track targets a plain unstyled <Rectangle> with no observing Trigger/Style/VisualState.

    In WPF/AVUI, UIElement.IsEnabled controls hit-testing/input routing only; Shape.OnRender paints
    Rectangle Fill and Stroke unconditionally unless a Trigger, Style, VisualState, or Binding observes it.
    """
    if prop not in _IS_ENABLED_PROPS or track.tag not in _IS_ENABLED_TRACK_TAGS:
        return False
    nodes = named_nodes.get(target)
    if not nodes or len(nodes) != 1:
        return False
    node = nodes[0]
    if node.tag != _UI + "Rectangle" or any(k.endswith(("Style", "OpacityMask", "Effect")) for k in node.attrib):
        return False
    if any(c.tag not in _RECT_ALLOWED_CHILDREN for c in node):
        return False
    return not _page_observes_is_enabled(page, target)


def _resource_ref_key(raw: str) -> str:
    key = raw.strip()
    if key.startswith("ResourceKey="):
        key = key[len("ResourceKey=") :].strip().strip("'\"")
    return key


def _unreferenced_storyboard_ids(page: ET.Element) -> set[int]:
    """Return `id(sb)` for keyed `<Storyboard x:Key>` resources never referenced anywhere on `page`.

    Strictly fail-closed: inline storyboards (outside `*.Resources` / `ResourceDictionary`),
    unkeyed storyboards, element-syntax `<StaticResource>`/`<DynamicResource>` or `*.Storyboard`
    property elements, or any page with an unrecognized `StoryboardController`/`EventFireTrigger`/
    `BeginStoryboard` reference are never excluded.
    """
    parent_map = {id(child): parent for parent in page.iter() for child in parent}
    referenced: set[str] = set()
    for el in page.iter():
        ltag = el.tag.split("}")[-1]
        if ltag.endswith(".Storyboard") or ltag in {"StaticResource", "DynamicResource"}:
            return set()
        if ltag == "StoryboardController":
            raw = el.get("Target")
            if raw is None or _RESOURCE_REF.search(raw) is None:
                return set()
        elif ltag in {"EventFireTrigger", "BeginStoryboard"}:
            raw = el.get("Storyboard")
            if raw is not None and _RESOURCE_REF.search(raw) is None:
                return set()
        for val in el.attrib.values():
            for match in _RESOURCE_REF.finditer(val):
                referenced.add(_resource_ref_key(match.group(1)))
        if el.text:
            for match in _RESOURCE_REF.finditer(el.text):
                referenced.add(_resource_ref_key(match.group(1)))
    unref: set[int] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        key = sb.get(f"{_X}Key", "").strip()
        parent = parent_map.get(id(sb))
        ptag = parent.tag.split("}")[-1] if parent is not None else ""
        if key and (ptag.endswith(".Resources") or ptag == "ResourceDictionary") and key not in referenced:
            unref.add(id(sb))
    return unref


def _iter_active_elements(page: ET.Element, skip_ids: set[int]):
    """Depth-first walk of `page` skipping subtrees rooted at `skip_ids`."""
    stack = [page]
    while stack:
        el = stack.pop()
        if id(el) in skip_ids:
            continue
        yield el
        stack.extend(reversed(list(el)))


def _page_has_vis_triggers(page: ET.Element, skip_ids: set[int]) -> bool:
    """True when `page` contains any Trigger, ControlTemplate, unkeyed Style, or non-empty VisualState."""
    for el in _iter_active_elements(page, skip_ids):
        ltag = el.tag.split("}")[-1]
        if ltag in _TRIGGER_OR_TEMPLATE_TAGS:
            return True
        if ltag == "Style" and f"{_X}Key" not in el.attrib:
            return True
        if ltag == "VisualState" and (len(el) > 0 or bool(el.attrib.keys() - {_NAME, "Name"})):
            return True
    return False


def _other_sbs_compatible(
    page: ET.Element,
    sb_key: str,
    tracks: dict,
    controlled_sbs: set[str],
    named_nodes: dict[str, list[ET.Element]],
    unref_sbs: set[int] | None = None,
) -> bool:
    """Confirm no other storyboard conflicts with AnalogGear targets (allows overridden single-play startup)."""
    skip = _unreferenced_storyboard_ids(page) if unref_sbs is None else unref_sbs
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        if id(other_sb) in skip:
            continue
        okey = other_sb.get(f"{_X}Key", "")
        if okey == sb_key:
            continue
        is_ctrl = okey in controlled_sbs
        for tr in other_sb.iter():
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            if tn not in tracks:
                continue
            prop = tr.get("Storyboard.TargetProperty", "")
            if _is_inert_rect_enabled(page, tr, tn, prop, named_nodes):
                continue
            if is_ctrl or not (_is_single_play(other_sb) and _is_single_play(tr)):
                return False
            pk = "vis" if prop in _VISIBILITY_PROPS else ("op" if prop in _OPACITY_PROPS else None)
            if pk is None or pk not in tracks[tn] or tracks[tn][pk][0][0] != 0.0:
                return False
    return True


def _parse_analog_gear(page: ET.Element) -> _AnalogGearPlan | None:
    """Parse `<StoryboardController SeekPct="{Binding AnalogGear}"/>` + `DigitalGaugeConfig`."""
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding AnalogGear}"]
    if len(ctrls) != 1:
        return None
    match = _TARGET_REF.search(ctrls[0].get("Target", ""))
    if match is None:
        return None
    sb_key = match.group(1).strip()
    gear_range = _page_gear_range(page)
    if gear_range is None:
        return None
    sbs = [sb for sb in page.findall(f".//{_UI}Storyboard") if sb.get(f"{_X}Key") == sb_key]
    if len(sbs) != 1:
        return None
    sb = sbs[0]
    if not _is_single_play(sb) or not _has_default_timing(sb) or "Duration" in sb.attrib or not len(sb):
        return None
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]] = {}
    for tr in sb:
        parsed = _parse_analog_track(tr)
        if parsed is None:
            return None
        tn, pk, kfs = parsed
        t_entry = tracks.setdefault(tn, {})
        if pk in t_entry:
            return None
        t_entry[pk] = kfs
    controlled_sbs = {
        m.group(1).strip()
        for c in page.findall(f".//{_LOCAL}StoryboardController")
        if (m := _TARGET_REF.search(c.get("Target", ""))) is not None
    }
    if not _other_sbs_compatible(page, sb_key, tracks, controlled_sbs, _named_nodes(page)):
        return None
    return _AnalogGearPlan(sb_key, gear_range[0], gear_range[1], tracks)


@dataclass(frozen=True)
class _TachPlan:
    max_rpm: int
    sb_keys: frozenset[str]
    flash_sb_keys: frozenset[str]
    # target_name -> prop_key ("vis" | "op") -> sorted tuple of (t, value, is_discrete)
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]]
    # EventTrigger Loaded Shift Lights Flash targets: target_name -> prop_key -> t=0 value
    flash_t0: dict[str, dict[str, str | float]]
    unsupported: frozenset[str]
    wipes: dict[str, wipe.Wipe]


def _page_max_rpm(page: ET.Element) -> int | None:
    """Read FH4's `<local:DigitalGaugeConfig MaxRpm="..."/>` (drives `{Binding Tach}` SeekPct = rpm / MaxRpm)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("MaxRpm")
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if not (math.isfinite(val) and val.is_integer()):
        return None
    rpm = int(val)
    return rpm if 1 <= rpm <= 65535 else None


def _parse_vis_op_track(
    track: ET.Element, *, allow_repeat: bool = False, any_time: bool = False
) -> tuple[str, str, tuple[tuple[float, str | float, bool], ...]] | None:
    valid_repeat = track.get("RepeatBehavior") in {None, "Forever"} if allow_repeat else _is_single_play(track)
    if (
        not valid_repeat
        or track.get("AutoReverse", "False") != "False"
        or not _has_default_timing(track)
        or "Duration" in track.attrib
        or "By" in track.attrib
        or "EasingFunction" in track.attrib
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    target = next((v for k, v in track.items() if k.endswith("TargetName")), None)
    prop = track.get("Storyboard.TargetProperty", "")
    tag = track.tag.split("}")[-1]
    if not target or not len(track):
        return None
    if tag == "ObjectAnimationUsingKeyFrames" and prop in _VISIBILITY_PROPS:
        prop_key = "vis"
        parsed = [_parse_vis_keyframe(kf, any_time=any_time) for kf in track]
    elif tag == "DoubleAnimationUsingKeyFrames" and prop in _OPACITY_PROPS:
        prop_key = "op"
        parsed = [_parse_double_keyframe(kf, unit_range=True, any_time=any_time) for kf in track]
    else:
        return None
    if any(p is None for p in parsed):
        return None
    kfs = tuple(p for p in parsed if p is not None)
    if any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return target, prop_key, kfs


def _parse_flash_storyboard(sb: ET.Element) -> list[tuple[str, str, str | float]] | None:
    """Validate one Loaded RepeatBehavior='Forever' flash storyboard; return `(target, prop, t0_val)` list."""
    if (
        not len(sb)
        or sb.get("AutoReverse", "False") != "False"
        or not _has_default_timing(sb)
        or "Duration" in sb.attrib
    ):
        return None
    sb_rep = sb.get("RepeatBehavior")
    if sb_rep not in {None, "Forever"}:
        return None
    seen: set[tuple[str, str]] = set()
    entries: list[tuple[str, str, str | float]] = []
    for tr in sb:
        if sb_rep != "Forever" and tr.get("RepeatBehavior") != "Forever":
            return None
        parsed = _parse_vis_op_track(tr, allow_repeat=True, any_time=True)
        if parsed is None:
            return None
        tn, pk, kfs = parsed
        if kfs[0][0] != 0.0 or (tn, pk) in seen:
            return None
        v0 = kfs[0][1]
        if (pk == "vis" and v0 != "Visible") or (pk == "op" and float(v0) <= 0.0):
            return None
        seen.add((tn, pk))
        entries.append((tn, pk, v0))
    return entries


def _parse_loaded_flash(
    page: ET.Element, sbs: dict[str, ET.Element], dup_keys: set[str], controlled_sbs: set[str]
) -> tuple[set[str], dict[str, dict[str, str | float]], set[str]]:
    """Parse FrameworkElement.Loaded RepeatBehavior='Forever' Shift Lights Flash vis/op tracks."""
    flash_sbs: set[str] = set()
    flash_t0: dict[str, dict[str, str | float]] = {}
    conflicts: set[str] = set()
    for trig in page.findall(f".//{_UI}EventTrigger"):
        if trig.get("RoutedEvent") != "FrameworkElement.Loaded":
            continue
        for bsb in trig.findall(f".//{_UI}BeginStoryboard"):
            m = _TARGET_REF.search(bsb.get("Storyboard", ""))
            if m is None:
                continue
            sk = m.group(1).strip()
            if sk in dup_keys or sk in controlled_sbs or sk in flash_sbs:
                continue
            sb = sbs.get(sk)
            entries = _parse_flash_storyboard(sb) if sb is not None else None
            if entries is None:
                continue
            flash_sbs.add(sk)
            for tn, pk, v0 in entries:
                dst = flash_t0.setdefault(tn, {})
                if pk in dst:
                    conflicts.add(tn)
                else:
                    dst[pk] = v0
    return flash_sbs, flash_t0, conflicts


def _tach_other_sbs_compatible(
    page: ET.Element,
    own_sbs: set[str],
    managed: set[str],
    tracks: dict,
    controlled_sbs: set[str],
    named_nodes: dict[str, list[ET.Element]],
    unref_sbs: set[int] | None = None,
) -> set[str]:
    """Return subset of `managed` targets conflicted by another storyboard (allows overridden single-play startup)."""
    skip = _unreferenced_storyboard_ids(page) if unref_sbs is None else unref_sbs
    bad: set[str] = set()
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        if id(other_sb) in skip:
            continue
        okey = other_sb.get(f"{_X}Key", "")
        if okey in own_sbs:
            continue
        is_ctrl = okey in controlled_sbs
        for tr in other_sb.iter():
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            if tn not in managed:
                continue
            prop = tr.get("Storyboard.TargetProperty", "")
            if _is_inert_rect_enabled(page, tr, tn, prop, named_nodes):
                continue
            if is_ctrl or not (_is_single_play(other_sb) and _is_single_play(tr)):
                bad.add(tn)
                continue
            pk = "vis" if prop in _VISIBILITY_PROPS else ("op" if prop in _OPACITY_PROPS else None)
            if pk is None or tn not in tracks or pk not in tracks[tn] or tracks[tn][pk][0][0] != 0.0:
                bad.add(tn)
    return bad


def _wipe_property(node: ET.Element, prop: str) -> tuple[int, str] | None:
    for axis, dim in enumerate(("Width", "Height")):
        if prop in {dim, f"(FrameworkElement.{dim})"}:
            return axis, "size"
    match = re.fullmatch(r"\(UIElement\.RenderTransform\)\.\(TransformGroup\.Children\)\[(\d+)\]\.\(([^)]+)\)", prop)
    group = node.find(f"{_UI}Rectangle.RenderTransform/{_UI}TransformGroup")
    if not match or group is None or int(match[1]) >= len(group):
        return None
    child = group[int(match[1])]
    for axis, suffix in enumerate("XY"):
        if child.tag == _UI + "ScaleTransform" and match[2] == "ScaleTransform.Scale" + suffix:
            return axis, "scale"
        if child.tag == _UI + "TranslateTransform" and match[2] == "TranslateTransform." + suffix:
            return axis, "shift"
    return None


def _wipe_keys(track: ET.Element) -> wipe.Keys | None:
    if (
        track.tag != _UI + "DoubleAnimationUsingKeyFrames"
        or not _is_single_play(track)
        or not _has_default_timing(track)
        or track.attrib.keys() & {"Duration", "By", "From", "To", "EasingFunction", "KeySpline"}
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    keys = []
    for child in track:
        key = _parse_double_keyframe(child, unit_range=False)
        if key is None or key[2] or (keys and key[0] <= keys[-1][0]):
            return None
        keys.append(key[:2])
    return tuple(keys) or None


def _parse_wipe(page: ET.Element, name: str, tracks: list[ET.Element]) -> wipe.Wipe | None:
    nodes = [n for n in page.iter() if (n.get(_NAME) or n.get("Name")) == name]
    if len(nodes) != 1 or nodes[0].tag != _UI + "Rectangle":
        return None
    curves = {}
    axis = None
    for track in tracks:
        prop = _wipe_property(nodes[0], track.get("Storyboard.TargetProperty", ""))
        keys = _wipe_keys(track)
        if prop is None or not keys or prop[1] in curves or (axis is not None and prop[0] != axis):
            return None
        axis, kind = prop
        curves[kind] = keys
    if axis is None:
        return None
    try:
        return wipe.rectangle(nodes[0], axis, curves)
    except (KeyError, ValueError, OverflowError):
        return None


def _collect_tach_sbs(
    page: ET.Element,
    ctrls: list[ET.Element],
    sbs: dict[str, ET.Element],
    dup_keys: set[str],
    named_nodes: dict[str, list[ET.Element]],
) -> tuple[set[str], dict, set[str], dict[str, list[ET.Element]]] | None:
    sb_keys: set[str] = set()
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]] = {}
    unsupported: set[str] = set()
    other: dict[str, list[ET.Element]] = {}
    for ctrl in ctrls:
        match = _TARGET_REF.search(ctrl.get("Target", ""))
        if match is None:
            return None
        sk = match.group(1).strip()
        if sk in dup_keys or sk not in sbs:
            return None
        if sk in sb_keys:
            continue
        sb = sbs[sk]
        if not _is_single_play(sb) or not _has_default_timing(sb) or "Duration" in sb.attrib:
            return None
        sb_keys.add(sk)
        for tr in sb:
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            parsed = _parse_vis_op_track(tr)
            if parsed is None:
                if tn and not _is_inert_rect_enabled(
                    page, tr, tn, tr.get("Storyboard.TargetProperty", ""), named_nodes
                ):
                    other.setdefault(tn, []).append(tr)
                continue
            ptn, pk, kfs = parsed
            entry = tracks.setdefault(ptn, {})
            if pk in entry:
                unsupported.add(ptn)
            else:
                entry[pk] = kfs
    return sb_keys, tracks, unsupported, other


def _parse_tach_plan(page: ET.Element) -> _TachPlan | None:
    """Parse `{Binding Tach}` StoryboardController(s) + `DigitalGaugeConfig.MaxRpm` + Loaded flash storyboards."""
    max_rpm = _page_max_rpm(page)
    if max_rpm is None:
        return None
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding Tach}"]
    if not ctrls:
        return None
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    named_nodes = _named_nodes(page)
    collected = _collect_tach_sbs(page, ctrls, sbs, dup_keys, named_nodes)
    if collected is None:
        return None
    sb_keys, tracks, unsupported, other = collected
    # A second binding seeking the same storyboard breaks the one-input proof.
    shared = any(
        c.get("SeekPct") != "{Binding Tach}" and m.group(1).strip() in sb_keys
        for c in page.findall(f".//{_LOCAL}StoryboardController")
        if (m := _TARGET_REF.search(c.get("Target", ""))) is not None
    )
    wipes = {}
    for name, pending in other.items():
        bar = None if shared else _parse_wipe(page, name, pending)
        if bar is None or name in tracks:
            unsupported.add(name)
        else:
            wipes[name] = bar
    controlled_sbs = {
        m.group(1).strip()
        for c in page.findall(f".//{_LOCAL}StoryboardController")
        if (m := _TARGET_REF.search(c.get("Target", ""))) is not None
    }
    flash_sbs, flash_t0, flash_conflicts = _parse_loaded_flash(page, sbs, dup_keys, controlled_sbs)
    unsupported.update(flash_conflicts)
    for tn in list(flash_t0):
        if tn in tracks or tn in wipes or tn in unsupported:
            unsupported.add(tn)
            flash_t0.pop(tn, None)
    managed = set(tracks) | set(flash_t0) | set(wipes)
    unsupported.update(
        _tach_other_sbs_compatible(page, sb_keys | flash_sbs, managed, tracks, controlled_sbs, named_nodes)
    )
    for tn in unsupported:
        tracks.pop(tn, None)
        wipes.pop(tn, None)
        flash_t0.pop(tn, None)
    if not tracks and not wipes:
        return None
    return _TachPlan(max_rpm, frozenset(sb_keys), frozenset(flash_sbs), tracks, flash_t0, frozenset(unsupported), wipes)


def _is_single_play(elem: ET.Element) -> bool:
    """True unless a Storyboard or timeline repeats or auto-reverses."""
    if elem.get("AutoReverse", "False") != "False":
        return False
    repeat = elem.get("RepeatBehavior")
    return repeat is None or repeat in {"1x", "1"}


def _opacity_ends_zero(track: ET.Element, sb: ET.Element) -> bool:
    """True when an uncontrolled Opacity animation plays once and ends at steady-state 0."""
    prop = track.get("Storyboard.TargetProperty", "")
    if prop not in _OPACITY_PROPS:
        return True
    if not (_is_single_play(sb) and _is_single_play(track)):
        return False
    keyframes = [k for k in track if "KeyFrame" in k.tag]
    if not keyframes:
        to_val = track.get("To")
        return to_val is not None and float(to_val) == 0.0
    last_val = keyframes[-1].get("Value")
    return last_val is not None and float(last_val) == 0.0


_BOUNDED_DOUBLE_KF_TAGS = frozenset({"LinearDoubleKeyFrame", "EasingDoubleKeyFrame", "DiscreteDoubleKeyFrame"})


def _track_values(track: ET.Element) -> list[float] | None:
    track_tag = track.tag.split("}")[-1]
    if (
        track_tag not in {"DoubleAnimation", "DoubleAnimationUsingKeyFrames"}
        or "By" in track.attrib
        or "EasingFunction" in track.attrib
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    children = list(track)
    try:
        if children:
            if track_tag != "DoubleAnimationUsingKeyFrames":
                return None
            if any(
                k.tag.split("}")[-1] not in _BOUNDED_DOUBLE_KF_TAGS
                or len(k) > 0
                or "KeySpline" in k.attrib
                or "EasingFunction" in k.attrib
                for k in children
            ):
                return None
            vals = [float(k.get("Value", "")) for k in children]
        else:
            vals = [float(track.attrib[a]) for a in ("From", "To") if a in track.attrib]
    except ValueError:
        return None
    return vals if vals and all(math.isfinite(v) for v in vals) else None


def _anim_prop_key(prop: str) -> str | None:
    suffixes = {
        "(RotateTransform.Angle)": "rot",
        "(ScaleTransform.ScaleX)": "sx",
        "(ScaleTransform.ScaleY)": "sy",
        "(TranslateTransform.X)": "tx",
        "(TranslateTransform.Y)": "ty",
    }
    for suffix, key in suffixes.items():
        if prop.endswith(suffix):
            return key
    if prop in {"(FrameworkElement.Width)", "Width"}:
        return "w"
    if prop in {"(FrameworkElement.Height)", "Height"}:
        return "h"
    return None


def _record_geom_anim(anim_map: dict[str, dict], target: str, track: ET.Element, prop: str) -> None:
    # Fill colour cannot move a shape. Keep the storyboard target for on-crop rejection (#935).
    if track.tag == _UI + "ColorAnimationUsingKeyFrames" and prop == "(Shape.Fill).(SolidColorBrush.Color)":
        return
    entry = anim_map.setdefault(target, {})
    key = _anim_prop_key(prop)
    vals = _track_values(track) if key is not None else None
    if key is None or vals is None:
        entry["other"] = None
        return
    lo, hi = min(vals), max(vals)
    prev = entry.get(key)
    entry[key] = (lo, hi) if prev is None else (min(prev[0], lo), max(prev[1], hi))


def _parse_startup_opacity_end(track: ET.Element) -> float | None:
    tag = track.tag.split("}")[-1]
    if tag == "DoubleAnimation":
        if len(track) > 0:
            return None
        raw = track.get("To")
        if raw is None:
            return None
        try:
            val = float(raw)
        except ValueError:
            return None
        return val if math.isfinite(val) and 0.0 <= val <= 1.0 else None
    if tag != "DoubleAnimationUsingKeyFrames" or not len(track):
        return None
    parsed = [_parse_double_keyframe(kf, unit_range=True, any_time=True) for kf in track]
    if any(p is None for p in parsed):
        return None
    kfs = [p for p in parsed if p is not None]
    if any(kfs[i + 1][0] < kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return float(kfs[-1][1])


def _parse_startup_vis_end(track: ET.Element) -> str | None:
    if track.tag.split("}")[-1] != "ObjectAnimationUsingKeyFrames" or not len(track):
        return None
    parsed = [_parse_vis_keyframe(kf, any_time=True) for kf in track]
    if any(p is None for p in parsed):
        return None
    kfs = [p for p in parsed if p is not None]
    if any(kfs[i + 1][0] < kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return str(kfs[-1][1])


def _triggered_startup_sbs(
    page: ET.Element, controlled_sbs: set[str]
) -> tuple[dict[str, ET.Element], set[str], set[str]]:
    """Collect valid single-play HoldEnd storyboards triggered by StartUp or FrameworkElement.Loaded."""
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    triggered: set[str] = set()
    for tr in page.findall(f".//{_LOCAL}EventFireTrigger"):
        if tr.get("Event") == "StartUp" and (m := _TARGET_REF.search(tr.get("Storyboard", ""))) is not None:
            triggered.add(m.group(1).strip())
    for trig in page.findall(f".//{_UI}EventTrigger"):
        if trig.get("RoutedEvent") != "FrameworkElement.Loaded":
            continue
        for bsb in trig.findall(f".//{_UI}BeginStoryboard"):
            if (m := _TARGET_REF.search(bsb.get("Storyboard", ""))) is not None:
                triggered.add(m.group(1).strip())
    valid_keys: set[str] = set()
    for k in triggered:
        if k in dup_keys or k in controlled_sbs or k not in sbs:
            continue
        sb = sbs[k]
        if _is_single_play(sb) and _has_default_timing(sb) and "Duration" not in sb.attrib:
            valid_keys.add(k)
    return sbs, dup_keys, valid_keys


def _startup_track_ok(tr: ET.Element, tn: str, non_startup_targets: set[str]) -> bool:
    return (
        tn not in non_startup_targets
        and _is_single_play(tr)
        and _has_default_timing(tr)
        and "Duration" not in tr.attrib
        and "By" not in tr.attrib
        and tr.get("IsAdditive", "False") == "False"
        and tr.get("IsCumulative", "False") == "False"
    )


def _startup_steady_states(
    page: ET.Element, controlled_sbs: set[str], unref_sbs: set[int] | None = None
) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(startup_hidden, startup_visible)` target names from triggered single-play startup storyboards."""
    sbs, dup_keys, valid_keys = _triggered_startup_sbs(page, controlled_sbs)
    if not valid_keys:
        return frozenset(), frozenset()
    skip = _unreferenced_storyboard_ids(page) if unref_sbs is None else unref_sbs
    non_startup_targets = {
        tn
        for sb in page.findall(f".//{_UI}Storyboard")
        if id(sb) not in skip and (sb.get(f"{_X}Key", "") not in valid_keys or sb.get(f"{_X}Key", "") in dup_keys)
        for e in sb.iter()
        if (tn := next((v for kk, v in e.items() if kk.endswith("TargetName")), None))
    }
    steady_op: dict[str, float] = {}
    steady_vis: dict[str, str] = {}
    bad: set[str] = set()
    for k in valid_keys:
        for tr in sbs[k]:
            tn = next((v for kk, v in tr.items() if kk.endswith("TargetName")), None)
            if not tn:
                continue
            if not _startup_track_ok(tr, tn, non_startup_targets):
                bad.add(tn)
                continue
            prop = tr.get("Storyboard.TargetProperty", "")
            if prop in _OPACITY_PROPS:
                val = _parse_startup_opacity_end(tr)
                if val is None or tn in steady_op:
                    bad.add(tn)
                else:
                    steady_op[tn] = val
            elif prop in _VISIBILITY_PROPS:
                val_s = _parse_startup_vis_end(tr)
                if val_s is None or tn in steady_vis:
                    bad.add(tn)
                else:
                    steady_vis[tn] = val_s
            else:
                bad.add(tn)
    hidden = frozenset(
        tn
        for tn in (steady_op.keys() | steady_vis.keys()) - bad
        if steady_op.get(tn) == 0.0 or steady_vis.get(tn) in {"Hidden", "Collapsed"}
    )
    visible = frozenset(
        tn
        for tn in (steady_vis.keys() - bad - hidden)
        if steady_vis.get(tn) == "Visible" and steady_op.get(tn) in (None, 1.0)
    )
    return hidden, visible


def _fuel_tg_prop(prop: str, node: ET.Element) -> str | None:
    """Validate Tier-2 TransformGroup child index/type for `{Binding Fuel}` static evaluation."""
    node_tag = node.tag.split("}")[-1]
    if node_tag not in _FUEL_TG_NODE_TAGS:
        return None
    match = _FUEL_TG_RE.fullmatch(prop)
    if match is None:
        return None
    spec = _FUEL_TG_PROPS.get(match.group(2))
    if spec is None:
        return None
    prop_key, want_type = spec
    idx = int(match.group(1))
    rt = node.find(f"{_UI}{node_tag}.RenderTransform")
    if rt is None or len(rt) != 1 or rt[0].tag != f"{_UI}TransformGroup" or rt[0].attrib:
        return None
    if any(e.get(_NAME) or e.get("Name") for e in rt.iter()):
        return None
    group = rt[0]
    if idx >= len(group) or group[idx].tag != f"{_UI}{want_type}":
        return None
    child_tags = [c.tag.split("}")[-1] for c in group]
    if len(child_tags) != len(set(child_tags)):
        return None
    return prop_key


def _parse_fuel_track(
    track: ET.Element, named_nodes: dict[str, list[ET.Element]]
) -> tuple[str, str, str | float] | None:
    """Validate one `{Binding Fuel}` keyframe track (`KeyTime <= 1.0`) and evaluate at `t = 1.0`."""
    if (
        not _is_single_play(track)
        or not _has_default_timing(track)
        or track.attrib.keys()
        & {"Duration", "By", "From", "To", "EasingFunction", "KeySpline", "AccelerationRatio", "DecelerationRatio"}
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    target = next((v for k, v in track.items() if k.endswith("TargetName")), None)
    prop = track.get("Storyboard.TargetProperty", "")
    tag = track.tag.split("}")[-1]
    if not target or not len(track):
        return None
    nodes = named_nodes.get(target)
    if not nodes or len(nodes) != 1:
        return None
    if tag == "ObjectAnimationUsingKeyFrames" and prop in _VISIBILITY_PROPS:
        prop_key = "vis"
        parsed = [_parse_vis_keyframe(kf) for kf in track]
    elif tag == "DoubleAnimationUsingKeyFrames":
        if prop in _OPACITY_PROPS:
            prop_key, unit_range = "op", True
        else:
            tg_key = _fuel_tg_prop(prop, nodes[0])
            if tg_key is None:
                return None
            prop_key, unit_range = tg_key, False
        parsed = [_parse_double_keyframe(kf, unit_range=unit_range) for kf in track]
    else:
        return None
    if any(p is None for p in parsed):
        return None
    kfs = [p for p in parsed if p is not None]
    if any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    # All keyframes satisfy 0 <= KeyTime <= 1.0 with FillBehavior="HoldEnd", so t = 1.0 evaluates to kfs[-1].
    return target, prop_key, kfs[-1][1]


def _fuel_sb_keys_exclusive(
    page: ET.Element,
    sbs: dict[str, ET.Element],
    dup_keys: set[str],
    unref_sbs: set[int],
    parent_map: dict[int, ET.Element],
) -> set[str] | None:
    """Resolve strictly exclusive `{Binding Fuel}` storyboard keys, or None on any conflict/ambiguity."""
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding Fuel}"]
    if not ctrls:
        return set()
    fuel_sb_keys: set[str] = set()
    for ctrl in ctrls:
        match = _TARGET_REF.search(ctrl.get("Target", ""))
        if match is None:
            return None
        sk = match.group(1).strip()
        if sk in dup_keys or sk not in sbs or id(sbs[sk]) in unref_sbs:
            return None
        fuel_sb_keys.add(sk)
    # Fail closed if any non-Fuel controller or non-Loaded trigger also references a Fuel storyboard.
    # Blend/AVUI attaches a StoryboardController's clock via <EventTrigger RoutedEvent="FrameworkElement.Loaded"><BeginStoryboard/>.
    for ctrl in page.findall(f".//{_LOCAL}StoryboardController"):
        if ctrl.get("SeekPct") == "{Binding Fuel}":
            continue
        raw = ctrl.get("Target", "")
        if any(_resource_ref_key(m.group(1)) in fuel_sb_keys for m in _RESOURCE_REF.finditer(raw)):
            return None
    for el in _iter_active_elements(page, unref_sbs):
        ltag = el.tag.split("}")[-1]
        if ltag not in {"EventFireTrigger", "BeginStoryboard"}:
            continue
        raw = el.get("Storyboard", "")
        if not any(_resource_ref_key(m.group(1)) in fuel_sb_keys for m in _RESOURCE_REF.finditer(raw)):
            continue
        parent = parent_map.get(id(el))
        if (
            ltag == "BeginStoryboard"
            and parent is not None
            and parent.tag == f"{_UI}EventTrigger"
            and parent.get("RoutedEvent") == "FrameworkElement.Loaded"
        ):
            continue
        return None
    return fuel_sb_keys


def _node_shares_hierarchy_target(node: ET.Element, other_targets: set[str], parent_map: dict[int, ET.Element]) -> bool:
    cur = parent_map.get(id(node))
    while cur is not None:
        if cur.get(_NAME) in other_targets or cur.get("Name") in other_targets:
            return True
        cur = parent_map.get(id(cur))
    return any(el.get(_NAME) in other_targets or el.get("Name") in other_targets for el in node.iter())


def _parse_fuel_static(
    page: ET.Element,
    named_nodes: dict[str, list[ET.Element]],
    unref_sbs: set[int],
) -> tuple[frozenset[str], Mapping[str, Mapping[str, str | float]]]:
    """Evaluate strictly exclusive `{Binding Fuel}` storyboards (`KeyTime <= 1.0`) statically at `SeekPct = 1.0`.

    DSF has no fuel consumption (constant full tank); FH4 renders `{Binding Fuel}` at `SeekPct = 1.0`
    in free roam and captures (#935 Part 9H / Rank 5 Batch 5D). Fails closed on any shared target,
    non-exclusive storyboard, `KeyTime > 1.0`, non-default timing, or unsupported property.
    """
    if _page_has_vis_triggers(page, unref_sbs):
        return frozenset(), _EMPTY_FUEL_T1
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    parent_map = {id(child): parent for parent in page.iter() for child in parent}
    fuel_sb_keys = _fuel_sb_keys_exclusive(page, sbs, dup_keys, unref_sbs, parent_map)
    if not fuel_sb_keys:
        return frozenset(), _EMPTY_FUEL_T1
    skip_ids = unref_sbs | {id(sbs[sk]) for sk in fuel_sb_keys}
    other_targets = {v for e in _iter_active_elements(page, skip_ids) for k, v in e.items() if k.endswith("TargetName")}
    fuel_map: dict[str, dict[str, str | float]] = {}
    for sk in sorted(fuel_sb_keys):
        sb = sbs[sk]
        if (
            not _is_single_play(sb)
            or not _has_default_timing(sb)
            or sb.attrib.keys() & {"Duration", "AccelerationRatio", "DecelerationRatio"}
            or not len(sb)
        ):
            return frozenset(), _EMPTY_FUEL_T1
        for tr in sb:
            parsed = _parse_fuel_track(tr, named_nodes)
            if parsed is None:
                return frozenset(), _EMPTY_FUEL_T1
            tn, pk, val = parsed
            if tn in other_targets or _node_shares_hierarchy_target(named_nodes[tn][0], other_targets, parent_map):
                return frozenset(), _EMPTY_FUEL_T1
            entry = fuel_map.setdefault(tn, {})
            if pk in entry:
                return frozenset(), _EMPTY_FUEL_T1
            entry[pk] = val
    frozen = MappingProxyType({tn: MappingProxyType(props) for tn, props in fuel_map.items()})
    return frozenset(fuel_sb_keys), frozen


def _page_context(page: ET.Element):
    styles: dict[str, dict[str, str]] = {}
    for style in page.findall(f".//{_UI}Style"):
        key = style.get(f"{_X}Key")
        if key:
            styles[key] = {s.get("Property", ""): s.get("Value", "") for s in style.findall(f"{_UI}Setter")}
    controlled_sbs = set()
    for ctrl in page.findall(f".//{_LOCAL}StoryboardController"):
        if match := _TARGET_REF.search(ctrl.get("Target", "")):
            controlled_sbs.add(match.group(1).strip())
    unref_sbs = _unreferenced_storyboard_ids(page)
    named_nodes = _named_nodes(page)
    fuel_sb_keys, fuel_t1 = _parse_fuel_static(page, named_nodes, unref_sbs)
    skip_sbs = unref_sbs | {
        id(sb) for sb in page.findall(f".//{_UI}Storyboard") if sb.get(f"{_X}Key", "") in fuel_sb_keys
    }
    all_targets = {v for e in _iter_active_elements(page, skip_sbs) for k, v in e.items() if k.endswith("TargetName")}
    if _page_has_vis_triggers(page, unref_sbs):
        all_targets.add(_VIS_TRIGGER_SENTINEL)
    active_zero_targets: set[str] = set()
    geom_targets: set[str] = set()
    anim_map: dict[str, dict] = {}
    for sb in page.findall(f".//{_UI}Storyboard"):
        if id(sb) in skip_sbs:
            continue
        is_controlled = sb.get(f"{_X}Key", "") in controlled_sbs
        for e in sb.iter():
            target = next((v for k, v in e.items() if k.endswith("TargetName")), None)
            if target is None:
                continue
            prop = e.get("Storyboard.TargetProperty", "")
            if prop not in _VIS_OR_OPACITY_PROPS and not (
                _is_noop_canvas_pos(e, target, prop, named_nodes)
                or _is_inert_rect_enabled(page, e, target, prop, named_nodes)
            ):
                geom_targets.add(target)
                _record_geom_anim(anim_map, target, e, prop)
            if is_controlled or not _opacity_ends_zero(e, sb):
                active_zero_targets.add(target)
    startup_hidden, startup_visible = _startup_steady_states(page, controlled_sbs, unref_sbs)
    return styles, all_targets, active_zero_targets, geom_targets, anim_map, startup_hidden, startup_visible, fuel_t1


# --- Live {Binding Tach} opacity/visibility LED bars & shift lights (FORZA_Dashboard) ---


def _eval_vis_limit(kfs: tuple[tuple[float, str | float, bool], ...], t: float, base: str, *, left: bool) -> str:
    val = base
    for kt, kv, _ in kfs:
        if (kt < t - 1e-12) if (left and t > 0.0) else (kt <= t + 1e-12):
            val = str(kv)
        else:
            break
    return val


def _eval_op_limit(kfs: tuple[tuple[float, str | float, bool], ...], t: float, base: float, *, left: bool) -> float:
    t0, v0, d0 = kfs[0]
    if t < t0 - 1e-12 or (left and t > 0.0 and abs(t - t0) <= 1e-12 and d0):
        if d0 or t0 <= 0.0:
            return base
        return base + (t / t0) * (float(v0) - base)
    for i in range(len(kfs) - 1):
        ti, vi, _ = kfs[i]
        tj, vj, dj = kfs[i + 1]
        if ti - 1e-12 <= t < tj - 1e-12:
            if dj or tj <= ti:
                return float(vi)
            return float(vi) + ((t - ti) / (tj - ti)) * (float(vj) - float(vi))
        if left and t > 0.0 and abs(t - tj) <= 1e-12:
            return float(vi) if dj else float(vj)
    return float(kfs[-1][1])


def _node_eff_op(plan: _TachPlan, name: str, base_vis: str, base_op: float, t: float, *, left: bool) -> float:
    if name in plan.flash_t0:
        ft = plan.flash_t0[name]
        vis = str(ft.get("vis", base_vis))
        op = float(ft.get("op", base_op))
        return op if vis == "Visible" else 0.0
    tr = plan.tracks.get(name)
    if not tr:
        return base_op if base_vis == "Visible" else 0.0
    vis = _eval_vis_limit(tr["vis"], t, base_vis, left=left) if "vis" in tr else base_vis
    if vis != "Visible":
        return 0.0
    return _eval_op_limit(tr["op"], t, base_op, left=left) if "op" in tr else base_op


def _chain_opacity_curve(
    plan: _TachPlan, chain: tuple[tuple[str, str, float], ...]
) -> tuple[tuple[float, float, float], ...] | None:
    """Exact piecewise-linear/step effective opacity `(t, v_left, v_right)` over ancestor->leaf chain."""
    has_flash = any(nm in plan.flash_t0 for nm, _, _ in chain)
    if has_flash:
        # A Loaded forever-flashing leaf must be gated by a {Binding Tach} ancestor Canvas hidden at t=0.
        ancestors = chain[:-1]
        if not any(
            nm in plan.tracks and _node_eff_op(plan, nm, bv, bo, 0.0, left=False) == 0.0 for nm, bv, bo in ancestors
        ):
            return None
    ts_set = {0.0, 1.0}
    for nm, _, _ in chain:
        for kfs in plan.tracks.get(nm, {}).values():
            for kt, _, _ in kfs:
                ts_set.add(kt)
    ts = sorted(ts_set)

    def eval_chain(t: float, *, left: bool) -> float:
        prod = 1.0
        for nm, bv, bo in chain:
            prod *= _node_eff_op(plan, nm, bv, bo, t, left=left)
            if prod == 0.0:
                return 0.0
        return prod

    pts: list[tuple[float, float, float]] = []
    for i, t in enumerate(ts):
        vl = eval_chain(t, left=True) if i > 0 else eval_chain(t, left=False)
        vr = eval_chain(t, left=False)
        if not (0.0 <= vl <= 1.0 and 0.0 <= vr <= 1.0):
            return None
        pts.append((t, vl, vr))
    # Reject simultaneous non-constant opacity ramps on two chain nodes (quadratic product).
    for (ta, _, vra), (tb, vlb, _) in itertools.pairwise(pts):
        if tb > ta + 1e-9:
            mid = eval_chain(0.5 * (ta + tb), left=False)
            if abs(mid - 0.5 * (vra + vlb)) > 1e-5:
                return None
    return _simplify_curve(tuple(pts))


def _simplify_curve(pts: tuple[tuple[float, float, float], ...]) -> tuple[tuple[float, float, float], ...]:
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        t, vl, vr = pts[i]
        if abs(vl - vr) > 1e-6:
            out.append(pts[i])
            continue
        ta, _, vra = out[-1]
        tb, vlb, _ = pts[i + 1]
        if tb > ta + 1e-12:
            interp = vra + ((t - ta) / (tb - ta)) * (vlb - vra)
            if abs(vl - interp) <= 1e-6:
                continue
        out.append(pts[i])
    out.append(pts[-1])
    return tuple(out)


def _sum_curves(
    ca: tuple[tuple[float, float, float], ...], cb: tuple[tuple[float, float, float], ...]
) -> tuple[tuple[float, float, float], ...] | None:
    """Exact pointwise sum of two piecewise-linear/step curves with strictly disjoint non-zero support."""

    def eval_curve(c: tuple[tuple[float, float, float], ...], t: float, *, left: bool) -> float:
        for i, (ti, vl, vr) in enumerate(c):
            if abs(t - ti) <= 1e-12:
                return vl if (left and i > 0) else vr
            if i + 1 < len(c) and ti < t < c[i + 1][0]:
                tj, vlj, _ = c[i + 1]
                return vr + ((t - ti) / (tj - ti)) * (vlj - vr)
        return c[-1][2]

    ts = sorted({t for t, _, _ in ca} | {t for t, _, _ in cb})
    samples: list[tuple[float, float, float, float, float]] = []
    for i, t in enumerate(ts):
        vla = eval_curve(ca, t, left=i > 0)
        vlb = eval_curve(cb, t, left=i > 0)
        vra = eval_curve(ca, t, left=False)
        vrb = eval_curve(cb, t, left=False)
        if (vla > 1e-6 and vlb > 1e-6) or (vra > 1e-6 and vrb > 1e-6):
            return None
        samples.append((t, vla, vlb, vra, vrb))
    for (_, _, _, vra, vrb), (_, vla_n, vlb_n, _, _) in itertools.pairwise(samples):
        if (vra + vla_n) > 1e-6 and (vrb + vlb_n) > 1e-6:
            return None
    pts = [(t, min(1.0, max(0.0, vla + vlb)), min(1.0, max(0.0, vra + vrb))) for t, vla, vlb, vra, vrb in samples]
    return _simplify_curve(tuple(pts))
