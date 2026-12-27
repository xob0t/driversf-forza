"""Render FH4's direct RPM instruments into DSF's two Wwise loop sets."""

import io
import os
import struct
import subprocess
import wave
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial

import numpy as np

from dsfforza.build import host_select
from dsfforza.convert import engine_sound as sound
from dsfforza.formats import fh4_audio, forza_audio


def decode(layer, executable):
    proc = subprocess.run(
        [str(executable), "-p", "-i", "-s", str(layer.stream), str(layer.bank)], capture_output=True, check=True
    )
    with wave.open(io.BytesIO(proc.stdout), "rb") as wav:
        rate = wav.getframerate()
        if wav.getsampwidth() != 2 or not rate:
            raise ValueError("Expected signed PCM16 from vgmstream")
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, wav.getnchannels())
        if len(pcm) != wav.getnframes():
            raise ValueError(f"Truncated FH4 wave {layer.stream}")
    if not pcm.size or not pcm[:, 0].any():
        raise ValueError(f"Silent FH4 wave {layer.stream}")
    # Same channel convention as engine_sound.read_wav; per-wave WAIT/INST+16
    # trim enters via layer.volume while DSF supplies crossfades and slot mix.
    return sound.ForzaLoop(
        f"{layer.bank.stem}_{layer.stream}",
        round(layer.rpm),
        round(layer.start),
        round(layer.end),
        layer.volume,
        rate,
        pcm[:, 0].astype(float) / 32768,
    )


def _unique_layers(event, layers):
    # Viper FD binds one stream twice at the same reference. Its overlapping
    # intervals describe one recording (research/fh4-audio.md, DSF conversion).
    result = []
    for layer in sorted(layers, key=lambda x: (x.rpm, x.start)):
        if result and round(result[-1].rpm) == round(layer.rpm):
            prev = result[-1]
            if (prev.bank, prev.stream, prev.rpm) != (layer.bank, layer.stream, layer.rpm) or prev.end < layer.start:
                raise ValueError(f"Ambiguous reference RPM in {event}")
            result[-1] = replace(prev, end=max(prev.end, layer.end), volume=max(prev.volume, layer.volume))
        else:
            result.append(layer)
    return result


_VGMSTREAM_WORKERS_ENV = "DSFFORZA_VGMSTREAM_WORKERS"
_DEFAULT_DECODE_WORKERS = 4


def _decode_workers(max_workers: int | None = None) -> int:
    """Concurrent vgmstream processes per car: 4 standalone, capped via env in multi-worker fleets."""
    if max_workers is not None:
        return min(_DEFAULT_DECODE_WORKERS, max(1, int(max_workers)))
    env = os.environ.get(_VGMSTREAM_WORKERS_ENV)
    if env is not None:
        try:
            return min(_DEFAULT_DECODE_WORKERS, max(1, int(env.strip())))
        except ValueError:
            return 1
    return _DEFAULT_DECODE_WORKERS


def recordings(audio, media, redline, *, max_workers: int | None = None):
    bank, groups = fh4_audio.sources(audio, media)
    data = {"et": bank, "emissions": {}, "missing": {}}
    selected = set(sound.pick_emissions({"emissions": groups, "missing": {}}).values())
    if not forza_audio.DEFAULT_VGMSTREAM.is_file():
        raise FileNotFoundError(forza_audio.DEFAULT_VGMSTREAM)
    vgm = forza_audio.vgmstream_path(None)
    worker_cap = _decode_workers(max_workers)
    for family in sorted(selected):
        event, layers = groups[family]
        unique = _unique_layers(event, layers)
        # Each vgmstream process reads the bank and writes only to its own
        # stdout. map yields results (and errors) in reference RPM order.
        workers = min(worker_cap, len(unique))
        if workers <= 1:
            loops = [decode(layer, vgm) for layer in unique]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                loops = list(pool.map(partial(decode, executable=vgm), unique))
        data["emissions"][family] = {
            "bank": layers[0].bank.name,
            "ht": event,
            "loops": loops,
        }
    # VSVH uses a lower and upper playback reference, normally the first
    # and last recordings (research/engine-sound.md). At the exclusive
    # engine limit of 15000 use the last recorded RPM instead of clipping.
    rpms = [loop.rpm for row in data["emissions"].values() for loop in row["loops"]]
    data["idle"] = min(rpms)
    data["redline"] = redline if redline < 15000 else max(rpms)
    return data


class _ElectricPlan(sound.Plan):
    def template(self, sid):
        sbak, vsvh = super().template(sid)
        # FH4 motors use ordinary RPM loops. Match the vanilla Volt (250)
        # and build_sound's motor-only path on every candidate, including
        # retries: no donor throttle or backfire events (research/fh4-audio.md).
        header = bytearray(vsvh)
        for offset in (0x14, 0x1C, 0x24, 0x28, 0x2C, 0x68, 0x6C, 0x70, 0x74, 0x78):
            struct.pack_into("<I", header, offset, 0)
        return sbak, bytes(header)


def plan(stream, entries, dsf, cars, database, media, redline, log=print, *, max_workers: int | None = None):
    try:
        data = recordings(cars.parent / "audio", media, redline, max_workers=max_workers)
        info = host_select.forza_info(media, {"FH4": database}, "FH4")
        ranking = host_select.rank(info, host_select.survey(dsf), allow_special=True, mode="sound")
        index = sound.vanilla_index(dsf)
        templates = sound.template_order(index, [r.id for r in ranking])
        engine = sound.engine_type(info.engine.cylinders, info.engine.layout)
    except (
        OSError,
        ValueError,
        LookupError,
        subprocess.CalledProcessError,
        wave.Error,
        struct.error,
        ET.ParseError,
        EOFError,
    ) as exc:
        log(f"FH4 engine audio unavailable for {media}: {exc}")
        return None, {"ok": False, "reason": str(exc)}
    plan_type = _ElectricPlan if info.engine.layout == "E" else sound.Plan
    return plan_type(
        stream, entries, media, "FH4", data, templates, index["reserved"], engine, info.engine.text(), log
    ), {}
