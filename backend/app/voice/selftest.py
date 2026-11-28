"""Echo self-test: does the assistant's own audio leak into the microphone?

The browser plays a known chirp through its speaker; the server records the mic stream during
playback (in memory only) and compares it with a baseline recorded just before. Two measures:

- ``correlation``: peak normalized cross-correlation between the chirp and the mic signal over
  lags of 0-500 ms (speaker-to-mic delay). Coherent leakage of the chirp shows up here even
  under background noise.
- ``energy_rise_db``: mic level during the chirp minus the baseline level.

Recommendation: ``half`` duplex if the chirp is clearly audible in the mic stream
(correlation >= 0.25, or energy rise >= 10 dB together with correlation >= 0.1), otherwise
``full``. These thresholds are HEURISTIC and were tuned on synthetic leaks only (see tests); a
real speaker/mic pair should be checked by ear too (docs/voice_report.md).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from app.voice.audio import F32, dbfs

CORR_HALF = 0.25
CORR_WITH_ENERGY = 0.1
ENERGY_HALF_DB = 10.0


def make_chirp(
    sample_rate: int = 16000, duration_s: float = 1.0, f0: float = 400.0, f1: float = 3200.0
) -> F32:
    """Linear chirp with 20 ms fades, amplitude 0.5."""
    t = np.arange(int(sample_rate * duration_s)) / sample_rate
    k = (f1 - f0) / duration_s
    x = 0.5 * np.sin(2 * np.pi * (f0 * t + 0.5 * k * t**2))
    fade = int(0.02 * sample_rate)
    ramp = np.linspace(0, 1, fade)
    x[:fade] *= ramp
    x[-fade:] *= ramp[::-1]
    return x.astype(np.float32)


@dataclass(frozen=True)
class EchoReport:
    """Self-test outcome."""

    correlation: float
    energy_rise_db: float
    recommended: str
    message: str


def analyze_leak(
    reference: F32, mic: F32, baseline: F32, sample_rate: int = 16000, max_lag_s: float = 0.5
) -> EchoReport:
    """Compare the mic recording during playback with the reference chirp."""
    max_lag = int(max_lag_s * sample_rate)
    n = len(reference)
    mic = mic[: n + max_lag]
    if len(mic) < n // 2:
        return EchoReport(
            0.0, 0.0, "full", "Not enough microphone audio was received during the test."
        )
    padded = np.zeros(n + max_lag, dtype=np.float64)
    padded[: len(mic)] = mic
    ref = reference.astype(np.float64)
    ref_norm = np.linalg.norm(ref) or 1.0
    # FFT cross-correlation for lags 0..max_lag.
    size = 1 << int(np.ceil(np.log2(len(padded) + n)))
    corr = np.fft.irfft(np.fft.rfft(padded, size) * np.conj(np.fft.rfft(ref, size)), size)[
        : max_lag + 1
    ]
    # Normalize by the energy of the mic window aligned with each lag.
    csum = np.concatenate([[0.0], np.cumsum(padded**2)])
    win = np.sqrt(np.maximum(csum[n : n + max_lag + 1] - csum[: max_lag + 1], 1e-12))
    score = float(np.max(np.abs(corr) / (ref_norm * win)))
    rise = (
        dbfs(mic.astype(np.float32)) - dbfs(baseline.astype(np.float32)) if len(baseline) else 0.0
    )
    leaky = score >= CORR_HALF or (rise >= ENERGY_HALF_DB and score >= CORR_WITH_ENERGY)
    if leaky:
        msg = (
            "The assistant's voice reaches the microphone "
            f"(correlation {score:.2f}, +{rise:.0f} dB). "
            "Half duplex is recommended: the mic is ignored while the assistant speaks."
        )
    else:
        msg = (
            f"Echo cancellation looks effective (correlation {score:.2f}, {rise:+.0f} dB). "
            "Full duplex is fine: you can interrupt with stop, wait or repeat."
        )
    return EchoReport(round(score, 3), round(rise, 1), "half" if leaky else "full", msg)
