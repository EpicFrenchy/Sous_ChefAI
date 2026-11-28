"""Offline noise-robustness and latency harness for the voice pipeline (V7/V7b).

Synthesizes user utterances with a Piper voice that is NOT the assistant's, mixes them with
synthetic kitchen noise at a target SNR, and runs the real VAD -> endpointer -> STT -> intent
stages. Used by ``scripts/noise_harness.py`` (full report) and a small CI smoke test.

Noise is generated with numpy from fixed seeds, so it is reproducible and license-free (CC0):

- ``stand_mixer``: motor hum (~110 Hz + harmonics), 4 Hz beater modulation, mechanical noise.
- ``running_water``: broadband hiss shaped toward 1-6 kHz with slow random fluctuation.
- ``sizzling``: dense random crackle (filtered impulses) over a high-frequency hiss.
- ``hood_fan``: steady low-frequency rumble (brown noise) plus blade-pass hum (~85 Hz).

These are stand-ins for real recordings. They approximate the spectra, not the exact texture.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from app.voice.audio import F32, dbfs, resample
from app.voice.endpointer import EndpointConfig, Endpointer, Utterance
from app.voice.intents import ParsedIntent, normalize, parse_intent
from app.voice.stt.base import SttContext, Transcript
from app.voice.stt.filters import garbage_reason
from app.voice.vad import SileroVAD, StreamingVAD

RATE = 16_000
NOISES = ("stand_mixer", "running_water", "sizzling", "hood_fan")


# --- noise synthesis -------------------------------------------------------------------


def _lowpass(x: np.ndarray, cutoff_hz: float, rate: int = RATE) -> np.ndarray:
    n = 101
    c = cutoff_hz / rate
    t = np.arange(n) - (n - 1) / 2
    h = 2 * c * np.sinc(2 * c * t) * np.hamming(n)
    out: np.ndarray = np.convolve(x, h / h.sum(), mode="same")
    return out


def _bandpass(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    out: np.ndarray = _lowpass(x, hi) - _lowpass(x, lo)
    return out


def make_noise(kind: str, seconds: float, seed: int = 0) -> F32:
    """Synthetic kitchen noise, normalized to RMS 0.1."""
    rng = np.random.default_rng(seed + NOISES.index(kind) * 1000)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    if kind == "stand_mixer":
        f0 = 110 + 3 * np.sin(2 * np.pi * 0.3 * t)
        phase = 2 * np.pi * np.cumsum(f0) / RATE
        hum = sum(np.sin(k * phase) / k for k in range(1, 8))
        mech = _bandpass(rng.standard_normal(n), 200, 4000)
        x = (0.6 * hum + 0.8 * mech / np.std(mech)) * (1 + 0.35 * np.sin(2 * np.pi * 4 * t))
    elif kind == "running_water":
        hiss = _bandpass(rng.standard_normal(n), 800, 6000)
        flutter = 1 + 0.4 * _lowpass(rng.standard_normal(n), 8) / 0.05
        x = hiss * np.clip(flutter, 0.3, 2.0)
    elif kind == "sizzling":
        hiss = _bandpass(rng.standard_normal(n), 2500, 7500)
        pops = (rng.random(n) < 0.004) * rng.standard_normal(n) * 8
        crackle = _bandpass(pops, 1500, 7500)
        x = 0.5 * hiss / np.std(hiss) + crackle / (np.std(crackle) + 1e-9)
    elif kind == "hood_fan":
        brown = np.cumsum(rng.standard_normal(n))
        brown = _bandpass(brown - np.mean(brown), 30, 1500)
        blade = np.sin(2 * np.pi * 85 * t) + 0.5 * np.sin(2 * np.pi * 170 * t)
        x = brown / np.std(brown) + 0.4 * blade
    else:
        raise ValueError(kind)
    x = x - np.mean(x)
    result: F32 = (0.1 * x / np.sqrt(np.mean(x**2))).astype(np.float32)
    return result


# --- mixing ----------------------------------------------------------------------------


def speech_bounds(x: F32, thresh_db: float = -45) -> tuple[float, float]:
    """First and last 10 ms block above ``thresh_db`` (clean signal)."""
    block = RATE // 100
    m = len(x) // block
    rms = np.sqrt(np.mean(x[: m * block].reshape(m, block) ** 2, axis=1) + 1e-12)
    idx = np.flatnonzero(20 * np.log10(rms) > thresh_db)
    if idx.size == 0:
        return 0.0, 0.0
    return float(idx[0] * block / RATE), float((idx[-1] + 1) * block / RATE)


@dataclass(frozen=True)
class Sample:
    """One test clip with ground truth."""

    text: str
    intent: str
    slot: str | None
    noise: str  # "clean" or a noise kind
    snr_db: float | None
    audio: F32
    speech_start_s: float
    speech_end_s: float
    voice: str = ""


def mix(
    speech: F32, noise: F32 | None, snr_db: float | None, lead_s: float = 0.6, tail_s: float = 1.2
) -> tuple[F32, float, float]:
    """Pad speech with lead/tail silence and add noise at ``snr_db`` (speech-active power)."""
    s0, s1 = speech_bounds(speech)
    active = speech[int(s0 * RATE) : int(s1 * RATE)]
    clip = np.concatenate(
        [np.zeros(int(lead_s * RATE)), speech, np.zeros(int(tail_s * RATE))]
    ).astype(np.float32)
    start, end = lead_s + s0, lead_s + s1
    if noise is None or snr_db is None:
        return clip, start, end
    ps = float(np.mean(active**2)) if active.size else float(np.mean(speech**2))
    reps = int(np.ceil(len(clip) / len(noise)))
    seg = np.tile(noise, reps)[: len(clip)]
    pn = float(np.mean(seg**2))
    gain = np.sqrt(ps / (pn * 10 ** (snr_db / 10)))
    return (clip + gain * seg).astype(np.float32), start, end


class UserVoice:
    """Synthesizes simulated-user utterances with a test-only Piper voice (16 kHz).

    Rendered naturally (Piper's noise scales on). Zeroing them makes output deterministic, but
    the flattened audio made short commands unrecognizable ("pause" heard as "test"), which
    measured the TTS, not the pipeline. Instead, each (voice, text, variant) is rendered once
    and cached on disk under the model cache (never in the repo), so reruns are reproducible.
    """

    def __init__(self, voice: str = "en_US-ryan-medium", cache: bool = True) -> None:
        from app.voice.models import model_dir
        from app.voice.tts.piper_local import PiperTTS

        self.tts = PiperTTS()
        self.voice = voice
        self.cache_dir = model_dir() / "harness_audio" / voice if cache else None

    def say(self, text: str, variant: int = 0) -> F32:
        """Speech for ``text`` at 16 kHz (cached per variant)."""
        import hashlib

        from app.voice.audio import read_wav, write_wav

        path = None
        if self.cache_dir is not None:
            key = hashlib.sha1(f"{text}|{variant}".encode()).hexdigest()[:16]
            path = self.cache_dir / f"{key}.wav"
            if path.exists():
                return read_wav(path)[0]
        a = self.tts.synthesize_sync(text, self.voice, 1.0)
        x = resample(a.samples, a.sample_rate, RATE)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_wav(path, x, RATE)
        return x


# --- running the pipeline offline ------------------------------------------------------


def wer(ref: str, hyp: str) -> tuple[int, int]:
    """(word edits, reference words) after intent-style normalization."""
    r, h = normalize(ref).split(), normalize(hyp).split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)], max(1, len(r))


@dataclass
class SampleResult:
    """Pipeline outcome for one sample."""

    sample: Sample
    utterances: int = 0
    text: str = ""
    rejected: str | None = None
    parsed: ParsedIntent | None = None
    word_errors: int = 0
    ref_words: int = 1
    endpoint_delay_ms: float | None = None
    vad_ms: float = 0.0
    stt_ms: float | None = None
    intent_ms: float | None = None
    false_triggers: int = 0
    extra: dict[str, float] = field(default_factory=dict)

    @property
    def intent_ok(self) -> bool:
        """Intent (and slot, if labeled) correct."""
        p = self.parsed
        if p is None:
            return self.sample.intent == "unknown"
        if p.intent.value != self.sample.intent:
            return False
        return self.sample.slot is None or (p.slot or "").lower() == self.sample.slot.lower()

    @property
    def missed(self) -> bool:
        """No utterance overlapped the true speech."""
        return self.utterances == 0


Transcriber = Callable[[F32, SttContext], Transcript]


def run_sample(
    sample: Sample,
    transcribe: Transcriber,
    context: SttContext,
    endpoint: EndpointConfig | None = None,
) -> SampleResult:
    """VAD -> endpointer -> STT -> intent for one clip; picks the utterance overlapping speech."""
    vad = StreamingVAD(SileroVAD())
    ep = Endpointer(endpoint)
    utts: list[Utterance] = []
    t0 = time.perf_counter()
    for i in range(0, len(sample.audio) - 319, 320):
        for w in vad.push(sample.audio[i : i + 320]):
            utts += [e for e in ep.push(w) if isinstance(e, Utterance)]
    # Flush trailing silence in case the clip ended mid-utterance.
    for _ in range(40):
        for w in vad.push(np.zeros(320, np.float32)):
            utts += [e for e in ep.push(w) if isinstance(e, Utterance)]
    res = SampleResult(sample, vad_ms=(time.perf_counter() - t0) * 1000)

    def overlap(u: Utterance) -> float:
        return max(
            0.0,
            min(u.timing.speech_end_s, sample.speech_end_s)
            - max(u.timing.speech_start_s, sample.speech_start_s),
        )

    hits = [u for u in utts if overlap(u) > 0]
    res.utterances = len(hits)
    res.false_triggers = len(utts) - len(hits)
    if not hits:
        res.word_errors, res.ref_words = wer(sample.text, "")
        return res
    best = max(hits, key=overlap)
    res.endpoint_delay_ms = (best.timing.endpoint_s - sample.speech_end_s) * 1000
    tr = transcribe(best.audio, context)
    reason = tr.rejected or garbage_reason(tr.text)
    res.text, res.rejected, res.stt_ms = tr.text, reason, tr.stt_ms
    res.word_errors, res.ref_words = wer(sample.text, "" if reason else tr.text)
    t1 = time.perf_counter()
    res.parsed = None if reason else parse_intent(tr.text)
    res.intent_ms = (time.perf_counter() - t1) * 1000
    if res.parsed is not None and res.parsed.intent.value == "unknown":
        res.parsed = None if sample.intent != "unknown" else res.parsed
    return res


def noise_only_triggers(
    kind: str, seconds: float, level_dbfs: float, transcribe: Transcriber, context: SttContext
) -> dict[str, float]:
    """Run noise alone: how many utterances, and how many would become commands."""
    x = make_noise(kind, seconds, seed=99)
    x = (x * 10 ** ((level_dbfs - dbfs(x)) / 20)).astype(np.float32)
    vad = StreamingVAD(SileroVAD())
    ep = Endpointer()
    utts: list[Utterance] = []
    for i in range(0, len(x) - 319, 320):
        for w in vad.push(x[i : i + 320]):
            utts += [e for e in ep.push(w) if isinstance(e, Utterance)]
    commands = 0
    for u in utts:
        tr = transcribe(u.audio, context)
        if tr.rejected or garbage_reason(tr.text):
            continue
        if parse_intent(tr.text).intent.value != "unknown":
            commands += 1
    return {"utterances": float(len(utts)), "commands": float(commands), "minutes": seconds / 60}


def percentile(xs: list[float], p: float) -> float:
    """Percentile (linear interpolation); nan for empty input."""
    return float(np.percentile(np.array(xs), p)) if xs else float("nan")
