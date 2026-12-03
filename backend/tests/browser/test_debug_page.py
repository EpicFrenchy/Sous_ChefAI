"""Real Chromium + fake microphone -> AudioWorklet -> resample -> WebSocket -> server level."""

from pathlib import Path

import numpy as np
import pytest

from app.voice.audio import write_wav
from app.voice.models import have_piper, have_whisper

pytestmark = pytest.mark.browser


def _tone_wav(path: Path) -> Path:
    rate = 48000
    t = np.arange(rate * 4) / rate
    x = 0.3 * np.sin(2 * np.pi * 440 * t)
    write_wav(path, x.astype(np.float32), rate)
    return path


def test_debug_page_streams_mic_audio(tmp_path: Path, live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    browser = browser_factory(_tone_wav(tmp_path / "tone.wav"))
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{live_server.url}/debug.html?autostart")
    page.wait_for_function("window.__voiceDebug.conn === 'open'", timeout=10_000)
    page.wait_for_function("window.__voiceDebug.framesSent > 100", timeout=10_000)
    page.wait_for_function("window.__voiceDebug.serverDbfs > -30", timeout=10_000)
    state = page.evaluate("window.__voiceDebug")
    assert state["sessionId"]
    # A 0.3-amplitude sine is about -13.5 dBFS; AGC/NS may change it somewhat.
    assert -30 < state["serverDbfs"] < 0
    if have_whisper() and have_piper():
        assert state["error"] == ""
    else:
        # Without the voice models the server now says so (instead of failing silently).
        assert state["error"] == "" or state["error"].startswith(("tts_failed", "stt_failed"))
        assert "make models" in state["error"] or state["error"] == ""
    assert not errors
    assert "AEC true" in page.inner_text("#device")


def test_insecure_context_error_is_shown(live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    browser = browser_factory()
    page = browser.new_page()
    # Simulate a non-secure context: the page must explain HTTPS/localhost, not fail silently.
    page.add_init_script("Object.defineProperty(window, 'isSecureContext', { get: () => false })")
    page.goto(f"{live_server.url}/debug.html")
    page.click("#start")
    page.wait_for_function("window.__voiceDebug.error !== ''", timeout=5_000)
    assert "HTTPS" in page.evaluate("window.__voiceDebug.error")


def test_permission_denied_is_shown(live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    browser = browser_factory()
    page = browser.new_page()
    page.add_init_script(
        "navigator.mediaDevices.getUserMedia = () => "
        "Promise.reject(new DOMException('denied', 'NotAllowedError'))"
    )
    page.goto(f"{live_server.url}/debug.html")
    page.click("#start")
    page.wait_for_function("window.__voiceDebug.error !== ''", timeout=5_000)
    assert "permission" in page.evaluate("window.__voiceDebug.error").lower()


def test_vad_detects_speech_through_the_browser(live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    """Speech fixture as the fake mic -> browser AEC/NS/AGC + resampler -> server VAD."""
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "audio" / "long_pause.wav"
    browser = browser_factory(fixture)
    page = browser.new_page()
    page.goto(f"{live_server.url}/debug.html?autostart")
    page.wait_for_function("window.__voiceDebug.conn === 'open'", timeout=10_000)
    # Each utterance produces an endpoint_delay metric once the endpointer fires.
    page.wait_for_function("'endpoint_delay' in window.__voiceDebug.metrics", timeout=15_000)
    delay = page.evaluate("window.__voiceDebug.metrics.endpoint_delay")
    assert 400 <= delay <= 700


@pytest.mark.models
def test_transcript_through_the_browser(live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    """Fake-mic speech -> browser -> VAD -> Whisper -> transcript on the debug page."""
    from app.voice.models import have_whisper

    if not have_whisper("base.en"):
        pytest.skip("run `make models`")
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "audio" / "long_pause.wav"
    page = browser_factory(fixture).new_page()
    page.goto(f"{live_server.url}/debug.html?autostart")
    page.wait_for_function("window.__voiceDebug.transcripts.length >= 2", timeout=30_000)
    texts = " ".join(page.evaluate("window.__voiceDebug.transcripts")).lower()
    assert "skip" in texts and "go back" in texts
    assert "stt" in page.evaluate("window.__voiceDebug.metrics")


def test_echo_selftest_runs_in_browser(tmp_path: Path, live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    """Self-test tone is played by the browser player, playback is reported, a result shows.

    Chromium's fake mic has no acoustic path from the speaker, so 'full' is the right answer.
    """
    rate = 48000
    noise = 0.003 * np.random.default_rng(0).standard_normal(rate * 8)
    wav = tmp_path / "quiet.wav"
    write_wav(wav, noise.astype(np.float32), rate)
    page = browser_factory(wav).new_page()
    page.goto(f"{live_server.url}/debug.html?autostart")
    page.wait_for_function("window.__voiceDebug.conn === 'open'", timeout=10_000)
    page.wait_for_timeout(1200)  # baseline audio
    page.click("#selftest")
    page.wait_for_function("window.__voiceDebug.selftest !== null", timeout=15_000)
    result = page.evaluate("window.__voiceDebug.selftest")
    assert result["recommended"] == "full"
    playback = page.evaluate("window.__voiceDebug.playback")
    assert f"started:{4_000_000_000}" in playback and f"ended:{4_000_000_000}" in playback


@pytest.mark.models
def test_cookie_session_by_voice_through_the_browser(  # type: ignore[no-untyped-def]
    tmp_path: Path, live_server, browser_factory
) -> None:
    """Spoken commands (fake mic) -> real VAD/Whisper/intent -> engine -> Piper TTS -> browser
    playback, with playback reports driving turn-taking. Fake mic: no acoustic echo path."""
    from app.voice.harness import UserVoice
    from app.voice.models import have_piper, have_whisper

    if not (have_whisper() and have_piper() and have_piper("en_US-ryan-medium")):
        pytest.skip("run `make models`")
    voice = UserVoice()
    track = np.zeros(16000 * 36, dtype=np.float32)
    for at, text in ((13.0, "done"), (21.0, "repeat that"), (28.0, "how much time is left")):
        x = voice.say(text)
        track[int(at * 16000) : int(at * 16000) + len(x)] += x
    wav = tmp_path / "commands.wav"
    write_wav(wav, track, 16000)
    browser = browser_factory(Path(f"{wav}%noloop"))
    page = browser.new_page()
    page.goto(f"{live_server.url}/debug.html?autostart&recipe=chocolate_chip_cookies")
    page.wait_for_function("window.__voiceDebug.conn === 'open'", timeout=15_000)
    page.wait_for_function(
        "window.__voiceDebug.spoken.some(t => t.endsWith('left on oven preheat.'))", timeout=60_000
    )
    spoken = page.evaluate("window.__voiceDebug.spoken")
    intents = page.evaluate("window.__voiceDebug.intents")
    assert spoken[0].startswith("Let's start by preheating the oven")
    assert spoken.count("Put the bowl on the scale.") == 2, spoken  # step text, then repeat
    assert {"done", "repeat", "time_left"} <= set(intents)
    playback = page.evaluate("window.__voiceDebug.playback")
    assert any(p.startswith("ended:") for p in playback)
    assert "first_audio" in page.evaluate("window.__voiceDebug.metrics")
