"""VAD and endpointing: state machine with scripted probabilities, and Silero on real speech."""

import json
from pathlib import Path

import numpy as np
import pytest

from app.voice.audio import read_wav
from app.voice.endpointer import (
    Discarded,
    EndpointConfig,
    Endpointer,
    EpState,
    SpeechStarted,
    Utterance,
)
from app.voice.vad import ScriptedVAD, SileroVAD, StreamingVAD, VadWindow, WebRtcVAD, make_vad

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "audio"
INDEX = json.loads((FIX / "index.json").read_text())
W = 320  # scripted window = 20 ms


def run_script(probs: list[float], cfg: EndpointConfig | None = None, marker: bool = True):  # type: ignore[no-untyped-def]
    """Feed scripted probabilities; window i carries samples filled with i (to trace pre-roll)."""
    ep = Endpointer(cfg)
    events = []
    for i, p in enumerate(probs):
        samples = np.full(W, float(i) if marker else 0.0, dtype=np.float32)
        events.extend(ep.push(VadWindow(p, samples, (i + 1) * W)))
    return ep, events


# --- state machine ------------------------------------------------------------------------


def test_utterance_with_pre_roll_and_tail() -> None:
    probs = [0.0] * 30 + [0.9] * 20 + [0.0] * 30  # 400 ms speech, then 600 ms silence
    _, ev = run_script(probs)
    starts = [e for e in ev if isinstance(e, SpeechStarted)]
    utts = [e for e in ev if isinstance(e, Utterance)]
    assert len(starts) == 1 and len(utts) == 1
    u = utts[0]
    assert u.timing.speech_start_s == pytest.approx(30 * 0.02)
    assert u.timing.speech_end_s == pytest.approx(50 * 0.02)
    # Endpoint after 500 ms of silence.
    assert u.timing.endpoint_delay_ms == pytest.approx(500, abs=20)
    # Audio = 300 ms pre-roll (windows 15..29) + 400 ms speech + 200 ms tail.
    markers = sorted({int(v) for v in u.audio[::W]})
    assert markers[0] == 15 and 29 in markers and 30 in markers
    assert len(u.audio) == (15 + 20 + 10) * W


def test_short_blip_is_not_speech_and_short_utterance_is_discarded() -> None:
    _, ev = run_script([0.0] * 10 + [0.9] * 2 + [0.0] * 40)  # 40 ms: never reaches start_ms
    assert ev == []
    _, ev = run_script([0.0] * 10 + [0.9] * 5 + [0.0] * 40)  # 100 ms < min_utterance 150 ms
    assert any(isinstance(e, Discarded) for e in ev)
    assert not any(isinstance(e, Utterance) for e in ev)


def test_hysteresis_keeps_utterance_through_dips() -> None:
    probs = [0.0] * 10 + [0.9] * 10 + [0.4] * 10 + [0.9] * 10 + [0.0] * 40
    _, ev = run_script(probs)
    utts = [e for e in ev if isinstance(e, Utterance)]
    assert len(utts) == 1
    assert utts[0].timing.duration_s == pytest.approx(30 * 0.02)


def test_pause_shorter_than_end_silence_joins() -> None:
    probs = [0.0] * 10 + [0.9] * 10 + [0.0] * 20 + [0.9] * 10 + [0.0] * 40  # 400 ms pause
    _, ev = run_script(probs)
    assert len([e for e in ev if isinstance(e, Utterance)]) == 1
    _, ev = run_script(probs, EndpointConfig(end_silence_ms=300))
    assert len([e for e in ev if isinstance(e, Utterance)]) == 2


def test_max_length_forces_endpoint() -> None:
    _, ev = run_script([0.9] * 600, EndpointConfig(max_utterance_ms=2000))
    utts = [e for e in ev if isinstance(e, Utterance)]
    assert len(utts) >= 5
    assert all(u.timing.reason == "max_length" for u in utts)
    assert utts[0].timing.duration_s == pytest.approx(2.0, abs=0.03)


def test_thresholds_configurable() -> None:
    probs = [0.0] * 10 + [0.6] * 20 + [0.0] * 40
    _, ev = run_script(probs)
    assert any(isinstance(e, Utterance) for e in ev)
    _, ev = run_script(probs, EndpointConfig(start_threshold=0.7))
    assert ev == []


def test_reset_drops_partial() -> None:
    ep, _ = run_script([0.0] * 5 + [0.9] * 10)
    assert ep.state is EpState.SPEECH
    ep.reset()
    assert ep.state.value == EpState.SILENCE.value  # .value: mypy keeps the earlier narrowing


def test_streaming_vad_rewindows() -> None:
    sv = StreamingVAD(ScriptedVAD([0.1, 0.9], window=512))
    out = [w for _ in range(10) for w in sv.push(np.zeros(320, np.float32))]  # 3200 samples
    assert [w.end_sample for w in out] == [512 * k for k in range(1, 7)]
    assert out[0].prob == 0.1 and out[1].prob == 0.9


# --- real models on real (synthetic) speech -----------------------------------------------


def _windows(name: str, model):  # type: ignore[no-untyped-def]
    x, rate = read_wav(FIX / f"{name}.wav")
    assert rate == 16000
    sv = StreamingVAD(model)
    return [w for i in range(0, len(x), 320) for w in sv.push(x[i : i + 320])]


def _utterances(name: str, cfg: EndpointConfig | None = None) -> list[Utterance]:
    ep = Endpointer(cfg)
    out: list[Utterance] = []
    for w in _windows(name, SileroVAD()):
        out.extend(e for e in ep.push(w) if isinstance(e, Utterance))
    return out


@pytest.mark.parametrize("name", ["done", "repeat_that", "time_left", "override_flour"])
def test_silero_finds_one_utterance_with_accurate_timing(name: str) -> None:
    seg = INDEX[name]["segments"][0]
    utts = _utterances(name)
    assert len(utts) == 1, name
    t = utts[0].timing
    assert abs(t.speech_start_s - seg["start_s"]) < 0.1
    assert abs(t.speech_end_s - seg["end_s"]) < 0.12
    assert 450 <= t.endpoint_delay_ms <= 560
    # Pre-roll: the utterance audio begins before true speech onset (first syllable kept).
    audio_start = t.speech_start_s - 0.3
    assert audio_start < seg["start_s"] - 0.1


def test_short_pause_joins_long_pause_splits() -> None:
    assert len(_utterances("short_pause")) == 1
    assert len(_utterances("long_pause")) == 2


def test_silero_ignores_silence_tone_and_noise() -> None:
    rng = np.random.default_rng(0)
    t = np.arange(16000 * 2) / 16000
    for sig in (
        np.zeros(32000),
        0.3 * np.sin(2 * np.pi * 440 * t),
        0.05 * rng.standard_normal(32000),
    ):
        sv = StreamingVAD(SileroVAD())
        ws = [
            w for i in range(0, len(sig), 320) for w in sv.push(sig[i : i + 320].astype(np.float32))
        ]
        assert max(w.prob for w in ws) < 0.5


def test_webrtc_fallback_detects_speech() -> None:
    ws = _windows("done", WebRtcVAD())
    assert ws[0].samples.shape == (480,)
    assert any(w.prob == 1.0 for w in ws) and ws[0].prob == 0.0


def test_make_vad() -> None:
    assert isinstance(make_vad("silero"), SileroVAD)
    assert isinstance(make_vad("webrtc"), WebRtcVAD)
    with pytest.raises(ValueError):
        make_vad("nope")
