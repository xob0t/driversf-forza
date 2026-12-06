"""Muted (volume <= 0) Forza HarmonicTuning loops (Part of #571): Forza disables
unwanted subsongs of a shared FSB by setting volume="0.000000" in the car's HT file
and widening adjacent active loops' rpm_min..rpm_max to cover the gap. Both
forza_engine and pick_loops exclude volume <= 0 loops so literal silence is never
encoded, and an all-muted emission is marked missing so pick_emissions falls back to
another audible emission. No game data is read.

uv run python tests/test_engine_sound_muted.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import struct
import tempfile
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from tests.test_discs import FM4, _disc
from tests.test_dlc import _zip

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio

ENGINES = "Media/audio/cars/Engines"
LOD1 = f"{ENGINES}/Soundbanks/LOD1"


def _loop(rpm: int, volume: float = 0.8, name: str | None = None) -> es.ForzaLoop:
    pcm = np.sin(np.linspace(0, 2 * np.pi, 128, endpoint=False))
    return es.ForzaLoop(name or f"L{rpm}", rpm, max(500, rpm - 300), rpm + 300, volume, 36000, pcm)


def _fsb(names: list[str]) -> bytes:
    """An FSB4 bank with 16-bit mono subsongs (parse_fsb reads their headers)."""
    data = bytes(64)
    headers = bytearray()
    for name in names:
        sub = bytearray(0x50)
        struct.pack_into("<H", sub, 0, 0x50)
        sub[2 : 2 + len(name)] = name.encode()
        struct.pack_into("<IIIIIi", sub, 32, 32, len(data), 0, 31, 0x10 | 0x20, 32000)
        struct.pack_into("<H", sub, 62, 1)
        headers.extend(sub)
    head = b"FSB4" + struct.pack("<IIIII", len(names), len(headers), len(data) * len(names), 0x40000, 0) + bytes(24)
    return head + bytes(headers) + data * len(names)


def _et(ht: dict[str, str]) -> bytes:
    nodes = "".join(f'<{tag}><Upgrade L0="{name}"/></{tag}>' for tag, name in ht.items())
    return (
        f'<EngineTuning><EngineSettings audio_rpm_idle="800" audio_rpm_redline="8550"/>{nodes}</EngineTuning>'
    ).encode()


def _ht(bank: str, group: str, rows: list[tuple[int, int, float]]) -> bytes:
    loops = "".join(
        f'<Loop wavebankindex="{idx}" rpm_min="{max(500, rpm - 300)}" '
        f'rpm_sample="{rpm}" rpm_max="{rpm + 300}" volume="{vol:.6f}"/>'
        for idx, rpm, vol in rows
    )
    return f'<Soundbank name="{bank}"><{group}>{loops}</{group}></Soundbank>'.encode()


def _fake_decode(_fsb_path: Path, fsb, folder: Path, _vgm: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for s in fsb.subsongs:
        path = folder / f"{s.index:02d}_{s.name.replace(' ', '_')}.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(s.rate)
            w.writeframes(struct.pack(f"<{s.samples}h", *([1000] * s.samples)))
        out.append(path)
    return out


def test_pick_loops_excludes_muted_loops_at_ends_and_middle():
    # Carrera GT / Charger SRT8 pattern: muted idle, interior, and top-end loops
    loops = [
        _loop(729, 0.0),
        _loop(1080, 0.4),
        _loop(1500, 0.0),
        _loop(2200, 0.6),
        _loop(3100, 0.8),
        _loop(4200, 0.8),
        _loop(5500, 0.0),
        _loop(6000, 0.8),
        _loop(7577, 1.0),
        _loop(8340, 0.0),
    ]
    chosen = es.pick_loops(loops, 6, redline=8550.0)
    assert len(chosen) == 6
    assert all(lp.volume > 0 for lp in chosen)
    assert [lp.rpm for lp in chosen] == [1080, 2200, 3100, 4200, 6000, 7577]


def test_pick_loops_splits_only_active_loops_when_fewer_than_slots():
    # Traffic_8D1_Duramax_EngAmb pattern (BUS_TOUR_12 / KEN_T440_12): 3 loops, middle muted
    loops = [_loop(735, 0.4, "idle"), _loop(1508, 0.0, "muted"), _loop(1978, 0.6, "high")]
    chosen = es.pick_loops(loops, 6, redline=2700.0)
    assert len(chosen) == 6
    assert all(lp.volume > 0 for lp in chosen)
    assert all("muted" not in lp.name for lp in chosen)
    assert chosen[0].rpm == 735 and chosen[-1].rpm == 1978


def test_pick_loops_does_not_fall_back_to_muted_loops_when_active_exceed_redline():
    # Muted loops below redline*1.1 must not be chosen over active loops above it
    loops = [_loop(1000, 0.0), _loop(2000, -0.1), _loop(6000, 0.8), _loop(7000, 0.8)]
    chosen = es.pick_loops(loops, 4, redline=4000.0)
    assert len(chosen) == 4
    assert all(lp.volume > 0 for lp in chosen)
    assert chosen[0].rpm == 6000 and chosen[-1].rpm == 7000


def test_pick_loops_falls_back_if_every_loop_is_muted():
    loops = [_loop(1000, 0.0), _loop(2000, 0.0), _loop(4000, 0.0)]
    chosen = es.pick_loops(loops, 4, redline=5000.0)
    assert len(chosen) == 4
    assert chosen[0].rpm == 1000 and chosen[-1].rpm == 4000


def test_forza_engine_skips_muted_loops_and_falls_back_on_all_muted_emission():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        disc = _disc(
            root / "fm4 disc 1.iso",
            FM4,
            1,
            2,
            files={
                f"{ENGINES}/enginetuning.zip": _zip(
                    {
                        "TST_Car_00_ET.xml": _et(
                            {
                                "EngineAmbient": "Car_EngAmb_HT.xml",
                                "Exhaust": "Car_Exh_HT.xml",
                                "EngineIntake": "Car_Int_HT.xml",
                            }
                        ),
                        "TST_Silent_00_ET.xml": _et({"Exhaust": "Car_Exh_HT.xml"}),
                    }
                ),
                f"{ENGINES}/harmonictuning.zip": _zip(
                    {
                        "Car_EngAmb_HT.xml": _ht(
                            "Car_EngAmb.fsb",
                            "EngineAmbient",
                            [(0, 900, 0.0), (1, 1500, 0.5), (2, 3000, 0.0), (3, 6000, 0.8)],
                        ),
                        "Car_Exh_HT.xml": _ht("Car_Exh.fsb", "ExhaustL", [(0, 1000, 0.0), (1, 4000, 0.0)]),
                        "Car_Int_HT.xml": _ht("Car_Int.fsb", "EngineIntake", [(0, 1200, 0.7), (1, 5000, 0.8)]),
                    }
                ),
                f"{LOD1}/Car_EngAmb.fsb": _fsb(["L0", "L1", "L2", "L3"]),
                f"{LOD1}/Car_Exh.fsb": _fsb(["E0", "E1"]),
                f"{LOD1}/Car_Int.fsb": _fsb(["I0", "I1"]),
            },
        )
        cache = root / "cache"
        with (
            mock.patch.object(es, "_decoded", _fake_decode),
            mock.patch.object(forza_audio, "vgmstream_path", lambda _given: Path("vgmstream-cli.exe")),
        ):
            forza = es.forza_engine("TST_Car_00", "fm4", [disc], cache)
            silent = es.forza_engine("TST_Silent_00", "fm4", [disc], cache)

        assert [lp.rpm for lp in forza["emissions"]["EngineAmbient"]["loops"]] == [1500, 6000]
        assert "Exhaust" not in forza["emissions"]
        assert "all 2 ExhaustL loops muted" in forza["missing"]["Exhaust"]
        # Exhaust was all-muted, so pick_emissions falls back to EngineIntake for set B
        assert es.pick_emissions(forza) == {"A": "EngineAmbient", "B": "EngineIntake"}

        # A car with only all-muted emissions has no usable emission -> host sound fallback
        assert not silent["emissions"]
        try:
            es.pick_emissions(silent)
        except LookupError as error:
            assert "all 2 ExhaustL loops muted" in str(error)
        else:
            raise AssertionError("all-muted car unexpectedly resolved an emission")
