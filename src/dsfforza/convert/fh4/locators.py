"""Extract authoritative stock exhaust tip locators from FH4 `Locators.xml`."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

from dsfforza.convert.forza2dsf.car import ExhaustLocator

from .wheels import _pitch_point, _pitch_vector

# ForzaTech FH4 exhaust particle/backfire locator names across all 759 stock
# player archives: 1,793 of 1,795 `carLocator_Exhaust*` rows match this
# numbered schema (747 cars; 12 cars have none). The sole non-matching rows are
# `JAG_Etype_61`'s orphaned `carLocator_exhaustL`/`carLocator_exhaustR` (identity
# rotation pointing +z forward, duplicating its valid `_001`/`_002`).
EXHAUST_LOCATOR_NAME = re.compile(r"carlocator_exhaust_\d+", re.IGNORECASE)
_UNBOUND_UPGRADE_LEVEL = 0xFFFFFFFF  # 4294967295: ForzaTech unbound locator sentinel
_ATTR_VALUE = re.compile(r'="([^"]*)"')


def _sanitize_xml(text: str) -> str:
    """Escape raw `<` and `>` inside attribute values (e.g. `BoneName="<root>"`)."""
    return _ATTR_VALUE.sub(
        lambda m: '="' + m.group(1).replace("<", "&lt;").replace(">", "&gt;") + '"',
        text,
    )


def _stock_part_ids(scene) -> dict[str, set[int]]:
    """Map ForzaTech upgrade part type name -> stock upgrade PartIds from `CarScene`.

    Uses the exact same stock criterion as `fh4.scene.stock(scene)`:
    `u.is_stock and u.parent_is_stock`. Cars without widebody upgrades omit
    `CarBody` (type 2) from `scene.upgradable_parts`; their stock body ID is
    `scene.ordinal * 1000` (matching `Data_CarBody.Id` and stock child parts'
    `car_body_id`).
    """
    stock_by_type: dict[str, set[int]] = {}
    if scene is None:
        return stock_by_type
    for part in getattr(scene, "upgradable_parts", ()) or ():
        get_name = getattr(part, "get_type_name", None)
        type_name = get_name() if callable(get_name) else None
        if not type_name:
            continue
        upgrades = getattr(part, "upgrades", None)
        if not isinstance(upgrades, dict):
            continue
        stock_by_type[type_name] = {
            int(u.id)
            for u in upgrades.values()
            if getattr(u, "is_stock", False) and getattr(u, "parent_is_stock", False)
        }
    ordinal = getattr(scene, "ordinal", None)
    if isinstance(ordinal, int) and ordinal > 0:
        stock_by_type.setdefault("CarBody", {ordinal * 1000})
    return stock_by_type


def _is_stock_locator(loc: ET.Element, stock_by_type: dict[str, set[int]]) -> bool:
    upg = loc.find("UpgradeInfo")
    if upg is None:
        return True
    try:
        part_id = int(upg.attrib.get("PartId", "-1"))
        upgrade_level = int(upg.attrib.get("UpgradeLevel", str(_UNBOUND_UPGRADE_LEVEL)))
    except ValueError:
        return False
    if part_id == -1:
        return upgrade_level == _UNBOUND_UPGRADE_LEVEL
    part_type = upg.attrib.get("PartType", "")
    return part_id in stock_by_type.get(part_type, ())


def _parse_locator_transform(loc: ET.Element) -> ExhaustLocator | None:
    """Decode `SceneTransform` position (row 4) and flow axis +Z (row 3) into ForzaCar space."""
    st = loc.find("SceneTransform")
    if st is None:
        return None
    attrib = st.attrib
    try:
        px = float(attrib["value._41"])
        py = float(attrib["value._42"])
        pz = float(attrib["value._43"])
        rx = float(attrib["value._31"])
        ry = float(attrib["value._32"])
        rz = float(attrib["value._33"])
    except (KeyError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (px, py, pz, rx, ry, rz)):
        return None
    norm = math.sqrt(rx * rx + ry * ry + rz * rz)
    if norm <= 1e-6 or not math.isfinite(norm):
        return None
    # FH4 scene space (+z front) -> ForzaCar space (-z front), matching
    # `fh4/mesh.py` (`xyz[:, 2] *= -1`, `nrm[:, 2] *= -1`).
    return ExhaustLocator(
        position=(px, py, -pz),
        direction=(rx / norm, ry / norm, -rz / norm),
    )


def exhaust_locators(archive, scene) -> list[ExhaustLocator]:
    """Read stock `carLocator_Exhaust_<N>` entries from an FH4 car archive's `Locators.xml`.

    Fails closed (returns `[]`) on missing/malformed `Locators.xml`, missing
    `CarScene`, or any non-finite/degenerate stock locator transform so callers
    fall back cleanly to `exhaust.find_tips`'s geometric detector.
    """
    if archive is None or scene is None:
        return []
    matches = [name for name in archive.namelist() if name.casefold() == "locators.xml"]
    if len(matches) != 1:
        return []
    try:
        raw = archive.read(matches[0]).decode("utf-8")
        root = ET.fromstring(_sanitize_xml(raw))
    except (UnicodeDecodeError, ET.ParseError, KeyError, OSError):
        return []
    stock_by_type = _stock_part_ids(scene)
    locators: list[ExhaustLocator] = []
    for loc in root.findall("Locator"):
        name_el = loc.find("Name")
        name = name_el.attrib.get("value", "") if name_el is not None else ""
        if not EXHAUST_LOCATOR_NAME.fullmatch(name):
            continue
        if not _is_stock_locator(loc, stock_by_type):
            continue
        parsed = _parse_locator_transform(loc)
        if parsed is None:
            return []
        locators.append(parsed)
    return locators


def pitch_exhaust_locators(
    locators: list[ExhaustLocator],
    y_pivot: float,
    mid_z: float,
    theta: float,
) -> list[ExhaustLocator]:
    """Apply ForzaCar stock rake pitch around `(0, y_pivot, mid_z)` to exhaust locators."""
    if not locators or abs(theta) <= 1e-6:
        return list(locators)
    c, s = math.cos(theta), math.sin(theta)
    return [
        replace(
            loc,
            position=_pitch_point(loc.position, y_pivot, mid_z, c, s),
            direction=_pitch_vector(loc.direction, c, s),
        )
        for loc in locators
    ]
