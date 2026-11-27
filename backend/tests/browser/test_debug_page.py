"""Real Chromium + fake microphone -> AudioWorklet -> resample -> WebSocket -> server level."""

from pathlib import Path

import numpy as np
import pytest

from app.voice.audio import write_wav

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
    assert state["error"] == ""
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
