"""PCM helpers: conversions, levels, WAV I/O and resampling for tests and tools."""

from __future__ import annotations

import io
import math
import wave
from pathlib import Path

import numpy as np
import numpy.typing as npt

F32 = npt.NDArray[np.float32]
I16 = npt.NDArray[np.int16]


def pcm16_to_float(data: bytes) -> F32:
    """s16le bytes -> float32 in [-1, 1)."""
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm16(x: npt.NDArray[np.floating]) -> bytes:
    """float in [-1, 1] -> s16le bytes (clipped)."""
    y = np.clip(np.asarray(x, dtype=np.float64), -1.0, 32767 / 32768)
    return (np.round(y * 32768.0)).astype("<i2").tobytes()


def dbfs(x: F32) -> float:
    """RMS level in dBFS (-120 for silence)."""
    if x.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20 * math.log10(rms) if rms > 1e-6 else -120.0


def peak_dbfs(x: F32) -> float:
    """Peak level in dBFS."""
    if x.size == 0:
        return -120.0
    p = float(np.max(np.abs(x)))
    return 20 * math.log10(p) if p > 1e-6 else -120.0


def resample(x: F32, src_rate: int, dst_rate: int) -> F32:
    """Band-limited resampling (FFT-free polyphase via linear interp after low-pass).

    Good enough for test fixtures and TTS output; the browser does its own resampling.
    """
    if src_rate == dst_rate:
        return x.astype(np.float32)
    if dst_rate < src_rate:
        # Windowed-sinc low-pass at 0.45 * dst_rate.
        cutoff = 0.45 * dst_rate / src_rate
        n = 63
        t = np.arange(n) - (n - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * t) * np.hamming(n)
        h /= h.sum()
        x = np.convolve(x, h, mode="same").astype(np.float32)
    n_out = round(len(x) * dst_rate / src_rate)
    src_t = np.arange(n_out) * (src_rate / dst_rate)
    out: F32 = np.interp(src_t, np.arange(len(x)), x).astype(np.float32)
    return out


def read_wav(path: Path | io.BytesIO) -> tuple[F32, int]:
    """Read a mono or stereo 16-bit WAV (stereo is mixed down)."""
    with wave.open(path if isinstance(path, io.BytesIO) else str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit WAV is supported")
        rate, ch = w.getframerate(), w.getnchannels()
        x = pcm16_to_float(w.readframes(w.getnframes()))
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1).astype(np.float32)
    return x, rate


def write_wav(path: Path | io.BytesIO, x: F32, rate: int) -> None:
    """Write mono 16-bit WAV."""
    with wave.open(path if isinstance(path, io.BytesIO) else str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(float_to_pcm16(x))


def frames(x: F32, frame_samples: int) -> list[F32]:
    """Split into whole frames, zero-padding the last one."""
    n = math.ceil(len(x) / frame_samples)
    padded = np.zeros(n * frame_samples, dtype=np.float32)
    padded[: len(x)] = x
    return [padded[i * frame_samples : (i + 1) * frame_samples] for i in range(n)]
