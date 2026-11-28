"""Noise harness: generators and mixing (always), plus a small real-model smoke run (models)."""

import numpy as np
import pytest

from app.voice.audio import dbfs
from app.voice.harness import (
    NOISES,
    Sample,
    make_noise,
    mix,
    percentile,
    run_sample,
    speech_bounds,
    wer,
)
from app.voice.models import have_piper, have_whisper


@pytest.mark.parametrize("kind", NOISES)
def test_noise_generators_are_deterministic_and_normalized(kind: str) -> None:
    a, b = make_noise(kind, 2.0, seed=3), make_noise(kind, 2.0, seed=3)
    assert np.array_equal(a, b)
    assert dbfs(a) == pytest.approx(-20.0, abs=0.1)
    assert not np.array_equal(a, make_noise(kind, 2.0, seed=4))


def test_noise_types_have_different_spectra() -> None:
    def centroid(x: np.ndarray) -> float:
        spec = np.abs(np.fft.rfft(x))
        f = np.fft.rfftfreq(len(x), 1 / 16000)
        return float((spec * f).sum() / spec.sum())

    c = {k: centroid(make_noise(k, 2.0)) for k in NOISES}
    assert c["hood_fan"] < c["stand_mixer"] < c["sizzling"]
    assert c["running_water"] > c["hood_fan"]


def test_mix_hits_target_snr() -> None:
    t = np.arange(16000) / 16000
    speech = (0.2 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    noise = make_noise("hood_fan", 5.0)
    clean, _, _ = mix(speech, None, None, lead_s=0.5, tail_s=0.5)
    for snr in (20.0, 5.0, 0.0):
        clip, s0, s1 = mix(speech, noise, snr, lead_s=0.5, tail_s=0.5)
        added = clip - clean  # exactly the added noise (SNR uses its power over the clip)
        active = slice(int(s0 * 16000), int(s1 * 16000))
        measured = 10 * np.log10(np.mean(clean[active] ** 2) / np.mean(added**2))
        assert measured == pytest.approx(snr, abs=0.5)
    clean, s0, s1 = mix(speech, None, None, lead_s=0.5, tail_s=0.5)
    assert speech_bounds(clean) == pytest.approx((0.5, 1.5), abs=0.02)


def test_wer() -> None:
    assert wer("go back a step", "Go back a step.") == (0, 4)
    assert wer("go back a step", "build back a step") == (1, 4)
    assert wer("done", "") == (1, 1)
    assert percentile([1.0, 2.0, 3.0], 50) == 2.0


@pytest.mark.models
@pytest.mark.skipif(
    not (have_whisper() and have_piper("en_US-ryan-medium")), reason="run `make models`"
)
def test_harness_smoke_real_models() -> None:
    from app.voice.harness import UserVoice
    from app.voice.stt.base import SttContext
    from app.voice.stt.whisper_local import FasterWhisperSTT

    stt = FasterWhisperSTT("base.en")
    voice = UserVoice()
    speech = voice.say("repeat that")
    assert np.array_equal(speech, voice.say("repeat that"))  # deterministic test voice
    clip, s0, s1 = mix(speech, make_noise("stand_mixer", 10.0), 20.0)
    r = run_sample(
        Sample("repeat that", "repeat", None, "stand_mixer", 20.0, clip, s0, s1),
        stt.transcribe_sync,
        SttContext.for_step(None),
    )
    assert r.utterances == 1 and r.intent_ok, r.text
    assert r.endpoint_delay_ms is not None and 450 < r.endpoint_delay_ms < 700
