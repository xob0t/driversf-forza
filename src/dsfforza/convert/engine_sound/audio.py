"""Audio waveform I/O, seamless loop cutting, resampling, and normalization."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from dsfforza.formats import wwise_bank as wb

from .constants import PEAK_TARGET, RATE

CUT_SLACK = 1e-9  # far above the float error of a correlation (about 1e-12 for 3000 samples)
XMA_FRAME_SAMPLES = 512  # Xbox 360 XMA2 MDCT frame size (4 x 128-sample subframes)


def _cut_candidates(x: np.ndarray, xf: int, lengths: range, tail_ref: np.ndarray):
    """The cut lengths of `seamless` that can have the largest correlation: every
    correlation at once (power-of-2 rfft cross-correlation + prefix-sum windowed energy;
    other sums than np.dot's, within ~1e-13 of them), those within CUT_SLACK of the
    largest. The loop then computes those exactly and in order. All of them if
    the inputs aren't plain finite floats."""
    if len(lengths) < 64 or xf < 1 or x.dtype != np.float64 or x.ndim != 1 or tail_ref.dtype != np.float64:
        return lengths
    lo, hi = lengths[0], lengths[-1]
    part = x[lo - xf : hi]
    if not (np.isfinite(part).all() and np.isfinite(tail_ref).all()):
        return lengths
    n_part = len(part)
    n_valid = n_part - xf + 1
    if xf >= 64:
        n_fft = 1 << (n_part - 1).bit_length()
        dots = np.fft.irfft(np.fft.rfft(part, n_fft) * np.conj(np.fft.rfft(tail_ref, n_fft)), n_fft)[:n_valid]
    else:
        dots = np.correlate(part, tail_ref, "valid")  # [k]: the cut at lo + k
    cs = np.empty(n_part + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(part * part, out=cs[1:])
    squares = np.maximum(0.0, cs[xf:] - cs[:-xf])
    approx = dots / (np.sqrt(squares) * np.linalg.norm(tail_ref) + 1e-12)
    return (lo + np.flatnonzero(approx >= approx.max() - CUT_SLACK)).tolist()


def seamless(x: np.ndarray, rate: int, max_seconds: float, fade: float = 0.06, rpm: float | None = None) -> np.ndarray:
    """A seamless loop of at most max_seconds cut from the continuous interior of x.

    Forza FSB4 subsongs are Xbox 360 XMA2 (512-sample MDCT frames): decoding from
    sample 0 starts with zero overlap-add history and ends at frame truncation, so
    x[-1] -> x[0] often carries a step discontinuity (even when len(x) <= max_seconds).
    Starting past XMA_FRAME_SAMPLES and the `fade` prefix makes `pre = x[start-xf:start]`
    exact-continuous with `x[start]`; crossfading the best-correlating tail into `pre`
    produces a zero-step wrap across both value and slope. Choosing `start` at a calm
    low-amplitude/low-slope point keeps resampling and IMA ADPCM block wrapping clean.
    When `rpm` is given, the tail search covers one 4-stroke firing cycle (2 crank
    revolutions = 120 / rpm seconds, at least `fade`).
    """
    n = len(x)
    cap = int(max_seconds * rate)
    if cap < 1:
        return x[:0]
    xf = min(int(fade * rate), cap // 3)
    margin = max(XMA_FRAME_SAMPLES, xf)
    if xf < 1 or n < margin + xf * 2 + wb.BLOCK_SAMPLES:
        return x if n <= cap else x[:cap]
    s_hi = min(margin + 2 * XMA_FRAME_SAMPLES, n - xf * 2 - wb.BLOCK_SAMPLES)
    if s_hi > margin:
        win = x[margin : s_hi + 1]
        slope = np.abs(win - x[margin - 1 : s_hi])
        start = margin + int(np.argmin(np.abs(win) + slope))
    else:
        start = margin
    pre = x[start - xf : start]
    end_lim = n - XMA_FRAME_SAMPLES if (n - start - XMA_FRAME_SAMPLES) >= xf * 2 + wb.BLOCK_SAMPLES else n
    max_len = min(cap, end_lim - start)
    if max_len < xf * 2:
        return x[start : start + cap] if start + cap <= n else x[:cap]
    if rpm is not None and rpm > 0:
        search = min(max_len - xf * 2, max(xf, int(math.ceil(120.0 / rpm * rate))))
    else:
        search = min(max_len - xf * 2, max(rate // 10, max_len // 3))
    lo = max(xf * 2, max_len - search)
    body = x[start : start + max_len]
    best, best_len = -2.0, max_len
    for length in _cut_candidates(body, xf, range(lo, max_len + 1), pre):
        seg = body[length - xf : length]
        c = float(np.dot(seg, pre) / (np.linalg.norm(seg) * np.linalg.norm(pre) + 1e-12))
        if c > best:
            best, best_len = c, length
    y = body[:best_len].copy()
    w = np.sin(np.linspace(0, math.pi / 2, xf)) ** 2
    y[best_len - xf :] = y[best_len - xf :] * (1 - w) + pre * w
    return y


def periodic_resample(x: np.ndarray, m: int) -> np.ndarray:
    """Resample one period of a periodic signal to exactly m samples (FFT)."""
    n = len(x)
    spec = np.fft.rfft(x)
    out = np.zeros(m // 2 + 1, dtype=complex)
    k = min(len(spec), len(out))
    out[:k] = spec[:k]
    if m % 2 == 0 and k == len(out) and k <= len(spec):
        out[-1] = out[-1].real
    return np.fft.irfft(out, m) * (m / n)


def to_bank_rate(x: np.ndarray, rate: int) -> np.ndarray:
    blocks = max(1, round(len(x) * RATE / rate / wb.BLOCK_SAMPLES))
    return periodic_resample(x, blocks * wb.BLOCK_SAMPLES)


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        ch, rate = w.getnchannels(), w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64) * (1.0 / 32768.0)
    return x.reshape(-1, ch)[:, 0], rate


def write_wav(path: Path, x: np.ndarray, rate: int = RATE) -> None:
    wb.write_wav(path, [np.clip(np.round(x * 32767), -32768, 32767).astype(int)], rate)


def _peak_normalize(x: np.ndarray, target: float = PEAK_TARGET) -> np.ndarray:
    """Peak-normalize a single loop WAV independently to `target` (0.97, matching vanilla
    DSF's median 0.968), preserving silent arrays."""
    peak = float(np.abs(x).max()) if len(x) else 0.0
    return x * (target / peak) if peak > 0 else x
