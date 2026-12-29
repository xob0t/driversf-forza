"""Garage maker groups: port_batch.garage_group's rule (register.lua's is in
tests/test_register_asi.py). With dsfcars.asi (ASI_GROUP_CAP) a maker keeps all its
cars in one group; with the vanilla 20-car cap the rest go to the shared FORZA groups.

    uv run python tests/test_garage_groups.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import configparser
import tempfile
from pathlib import Path
from unittest.mock import patch

from dsfforza import REPO
from dsfforza.build import car_gui, port_batch
from dsfforza.game import gui_assets


def test_garage_group_asi_one_group():
    counts = {"ID:1": 45}
    assert port_batch.garage_group("ID:1", counts, port_batch.ASI_GROUP_CAP, port_batch.ASI_GROUPS_CAP) == "ID:1"


def test_asi_group_budget():
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read(REPO / "tools/asi/dsfcars.ini", encoding="utf-8")
    limit = config.getint("garage", "max_groups")
    assert limit == 256
    assert limit - 1 == port_batch.ASI_GROUPS_CAP  # planner reserves one slot for other mods
    counts = {f"M{i}": 1 for i in range(limit - 3)}
    assert port_batch.garage_group("NEW", counts, port_batch.ASI_GROUP_CAP, port_batch.ASI_GROUPS_CAP) == "NEW"
    counts["NEW"] = 1
    assert port_batch.garage_group("EXTRA", counts, port_batch.ASI_GROUP_CAP, port_batch.ASI_GROUPS_CAP) == "ADDED CARS"


def test_register_uses_live_group_limit():
    from tests import test_register_asi as register

    # Run the real Lua with an empty garage and one non-selectable host. Only
    # the final slot is reserved for overflow, even with an older plugin.
    with tempfile.TemporaryDirectory() as tmp:
        stats = Path(tmp) / "vehiclestats.lua"
        stats.write_text("vehicleStats = { [266] = {} }", encoding="utf-8")
        with patch.object(register, "STATS", stats):
            for limit in (120, 256):
                cars = register.ported(n=limit + 1, makes=limit + 1)
                lua, _ = register.run(True, groups=limit, cars=cars)
                entries = lua.globals().vehicleStats
                assert entries[304 + limit - 2].ManufacturerName == f"MAKE{limit - 2}"
                assert (
                    entries[304 + limit - 1].ManufacturerName == entries[304 + limit].ManufacturerName == "ADDED CARS"
                )


def test_cross_game_maker_keys():
    for canonical, aliases in {
        "PORSCHE": ["POR", "Porsche"],
        "CITROËN": ["Citroen", "Citroën"],
        "TESLA": ["TES"],
        "LINCOLN": ["LIN"],
        "ALFA ROMEO": ["Alfa", "AlfaRomeo"],
        "ASTON MARTIN": ["Aston", "AstonMartin"],
        "LAND ROVER": ["LandRover"],
        "MERCEDES-BENZ": ["Mercedes", "Mercedes Benz"],
        "VOLKSWAGEN": ["VW"],
        "DODGE": ["Viper", "SRT"],
        "GMC": ["GMC Truck"],
    }.items():
        assert all(gui_assets.dsf_make(make) == canonical for make in [canonical, *aliases])
    assert gui_assets.dsf_make("Mercedes-AMG") == "MERCEDES-AMG"
    assert gui_assets.dsf_make("Land Rover", "Range Rover Sport SVR") == "RANGE ROVER"
    assert gui_assets.dsf_make("Mercedes", "SLR McLaren") == "MCLAREN"


def test_legacy_package_groups():
    # IDs are allocated before register.lua sees the opaque ID:n strings.
    makes = {"LINCOLN": (254, "ID:242765")}
    with tempfile.TemporaryDirectory() as tmp, patch.object(gui_assets, "vanilla_codes", return_value=(makes, {})):
        cars = []
        for i, group in enumerate(("POR", "PORSCHE", "LIN", "CITROEN", "CITROËN"), 1):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            (folder / "badge.png").touch()
            manifest = {"names": {"maker_group": group, "model": f"M{i}"}}
            cars.append({"id": i, "key": str(i), "manifest": manifest, "folder": folder})
        hud, glyphs, strings, _ = car_gui._plan_entries(cars[::-1], {}, set(), set(), emblem=set())
        for old, new, name in [(1, 2, "PORSCHE"), (4, 5, "CITROËN")]:
            assert hud[old]["ManufacturerName"] == hud[new]["ManufacturerName"]
            assert strings[int(hud[old]["ManufacturerName"].split(":")[1])] == name
            code = hud[old]["ManufacturerGlyph"]
            assert code == hud[new]["ManufacturerGlyph"]
            assert glyphs[code] == ("badge", Path(tmp) / str(new) / "badge.png")
        assert (hud[3]["Manufacturer"], hud[3]["ManufacturerName"]) == makes["LINCOLN"]
        assert len(glyphs) == 2
        assert cars[0]["manifest"]["names"]["maker_group"] == "POR"
        hud, glyphs, *_ = car_gui._plan_entries(cars[:1], {}, set(), set(), emblem=set())
        assert glyphs[hud[1]["ManufacturerGlyph"]] == ("badge", Path(tmp) / "1/badge.png")


def test_garage_group_vanilla_cap():
    counts = {"ID:1": 19}
    assert port_batch.garage_group("ID:1", counts, 19, 119) == "ADDED CARS"
    counts["ADDED CARS"] = 19
    assert port_batch.garage_group("ID:1", counts, 19, 119) == "ADDED CARS 2"
    # no group left: not listed
    full = {f"M{i}": 1 for i in range(118)} | {"ID:1": 19, "ADDED CARS": 19}
    assert port_batch.garage_group("ID:1", full, 19, 119) is None
