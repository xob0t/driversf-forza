"""Unit tests for forza_audio pluggable bank decoder hook, engine_sound._decoded, and web_worker bridge."""

from __future__ import annotations

import importlib.util
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dsfforza import REPO
from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa


def _make_wav_bytes(samples: list[int], rate: int = 36000, channels: int = 1) -> bytes:
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    byte_rate = rate * channels * 2
    block_align = channels * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        byte_rate,
        block_align,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def _make_fsb(names: list[str]) -> tuple[bytes, fa.Fsb]:
    """Build a minimal valid FSB4 header + dummy XMA payload for unit testing."""
    headers = bytearray()
    payloads = bytearray()
    for name in names:
        name_bytes = name.encode("ascii")[:30].ljust(30, b"\0")
        hdr = bytearray(0x50)
        struct.pack_into("<H", hdr, 0, 0x50)
        hdr[2:32] = name_bytes
        struct.pack_into("<IIIIIi", hdr, 32, 64, 2048, 0, 63, 0x01000002, 36000)
        struct.pack_into("<H", hdr, 62, 1)
        headers.extend(hdr)
        payloads.extend(b"\x00" * 2048)
    main = struct.pack("<4sIIIII", b"FSB4", len(names), len(headers), len(payloads), 0x40000, 0x40)
    main += b"\x00" * (0x30 - len(main))
    raw = bytes(main + headers + payloads)
    return raw, fa.parse_fsb(raw)


def _load_web_worker():
    spec = importlib.util.spec_from_file_location("web_worker", REPO / "tools" / "web-builder" / "web_worker.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestBankDecoderHook(unittest.TestCase):
    def tearDown(self) -> None:
        fa.set_bank_decoder(None)

    def test_set_and_get_bank_decoder(self) -> None:
        self.assertIsNone(fa.get_bank_decoder())

        def fake_decoder(_fsb_path: Path, _fsb: fa.Fsb, _out_dir: Path) -> list[Path]:
            return []

        fa.set_bank_decoder(fake_decoder)
        self.assertIs(fa.get_bank_decoder(), fake_decoder)
        fa.set_bank_decoder(None)
        self.assertIsNone(fa.get_bank_decoder())

    def test_decode_bank_uses_registered_hook_without_subprocess(self) -> None:
        raw, fsb = _make_fsb(["Loop_1000", "Loop_2000"])
        calls: list[tuple[Path, int, Path]] = []

        def fake_decoder(fsb_path: Path, parsed: fa.Fsb, out_dir: Path) -> list[Path]:
            calls.append((fsb_path, len(parsed.subsongs), out_dir))
            written = []
            for sub in parsed.subsongs:
                p = (out_dir / f"{sub.index:02d}_{fa.safe(sub.name)}.wav").resolve()
                p.write_bytes(_make_wav_bytes([0, 100, -100, 0]))
                written.append(p)
            return written

        fa.set_bank_decoder(fake_decoder)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsb_path = root / "test.fsb"
            fsb_path.write_bytes(raw)
            out_dir = root / "wavs"
            with mock.patch.object(fa.subprocess, "run") as mock_run:
                written = fa.decode_bank(fsb_path, fsb, out_dir)
                mock_run.assert_not_called()

            self.assertEqual(len(calls), 1)
            self.assertEqual(len(written), 2)
            self.assertEqual([p.name for p in written], ["00_Loop_1000.wav", "01_Loop_2000.wav"])
            self.assertTrue(all(p.is_file() for p in written))

    def test_decode_bank_raises_when_hook_returns_incomplete_wavs(self) -> None:
        raw, fsb = _make_fsb(["Loop_1000", "Loop_2000"])
        fa.set_bank_decoder(lambda _p, _f, _o: [])
        with tempfile.TemporaryDirectory() as tmp:
            fsb_path = Path(tmp) / "test.fsb"
            fsb_path.write_bytes(raw)
            with self.assertRaises(RuntimeError):
                fa.decode_bank(fsb_path, fsb, Path(tmp) / "wavs")

    def test_engine_sound_decoded_skips_vgmstream_path_when_hook_registered(self) -> None:
        raw, fsb = _make_fsb(["Idle_0800", "High_6000"])

        def fake_decoder(_fsb_path: Path, parsed: fa.Fsb, out_dir: Path) -> list[Path]:
            out_dir.mkdir(parents=True, exist_ok=True)
            written = []
            for sub in parsed.subsongs:
                p = (out_dir / f"{sub.index:02d}_{fa.safe(sub.name)}.wav").resolve()
                p.write_bytes(_make_wav_bytes([10, 20, 30, 40]))
                written.append(p)
            return written

        fa.set_bank_decoder(fake_decoder)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsb_path = root / "bank.fsb"
            fsb_path.write_bytes(raw)
            folder = root / "bank"
            with mock.patch.object(fa, "vgmstream_path", side_effect=AssertionError("should not probe vgmstream")):
                wavs = es._decoded(fsb_path, fsb, folder, None)

            self.assertEqual([w.name for w in wavs], ["00_Idle_0800.wav", "01_High_6000.wav"])
            self.assertTrue(all(w.is_file() for w in wavs))

    def test_engine_sound_decoded_errors_without_hook_or_vgmstream(self) -> None:
        raw, fsb = _make_fsb(["Idle_0800"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsb_path = root / "bank.fsb"
            fsb_path.write_bytes(raw)
            missing_exe = root / "does-not-exist-vgmstream.exe"
            with self.assertRaises(LookupError):
                es._decoded(fsb_path, fsb, root / "bank", missing_exe)


class TestWebWorkerXmaBridge(unittest.TestCase):
    def tearDown(self) -> None:
        fa.set_bank_decoder(None)

    def test_install_xma_decoder_bank_mode_with_js_proxy(self) -> None:
        ww = _load_web_worker()
        raw, fsb = _make_fsb(["ExhL_01000", "ExhL_02000"])
        wav_a = _make_wav_bytes([1, 2, 3, 4])
        wav_b = _make_wav_bytes([5, 6, 7, 8])
        destroyed: list[str] = []

        class FakeProxy:
            def __init__(self, payload: bytes, tag: str) -> None:
                self._payload = payload
                self._tag = tag

            def to_bytes(self) -> bytes:
                return self._payload

            def destroy(self) -> None:
                destroyed.append(self._tag)

        class FakeEntries(list):
            def destroy(self) -> None:
                destroyed.append("entries")

        bridge = SimpleNamespace(
            decodeFsbBank=lambda data: (
                FakeEntries(
                    [
                        SimpleNamespace(index=1, name="ExhL_02000", wavBytes=FakeProxy(wav_b, "b")),
                        SimpleNamespace(index=0, name="ExhL_01000", wavBytes=FakeProxy(wav_a, "a")),
                    ]
                )
                if data == raw
                else FakeEntries([])
            )
        )

        self.assertTrue(ww.install_xma_decoder(bridge))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsb_path = root / "bank.fsb"
            fsb_path.write_bytes(raw)
            written = fa.decode_bank(fsb_path, fsb, root / "out")
            self.assertEqual([p.name for p in written], ["00_ExhL_01000.wav", "01_ExhL_02000.wav"])
            self.assertEqual(written[0].read_bytes(), wav_a)
            self.assertEqual(written[1].read_bytes(), wav_b)
        self.assertEqual(sorted(destroyed), ["a", "b", "entries"])

    def test_install_xma_decoder_subsong_mode(self) -> None:
        ww = _load_web_worker()
        raw, fsb = _make_fsb(["Eng_01000", "Eng_02000"])
        wavs = [_make_wav_bytes([10, 20]), _make_wav_bytes([30, 40])]
        bridge = SimpleNamespace(decodeFsbSubsong=lambda _data, idx: wavs[idx])

        self.assertTrue(ww.install_xma_decoder(bridge))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsb_path = root / "bank.fsb"
            fsb_path.write_bytes(raw)
            written = fa.decode_bank(fsb_path, fsb, root / "out")
            self.assertEqual([p.read_bytes() for p in written], wavs)


if __name__ == "__main__":
    unittest.main()
