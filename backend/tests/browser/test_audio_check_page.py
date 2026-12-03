"""The /audio-check page in real Chromium with a fake microphone saying "how much time is left".

With the voice models installed every step passes (the test answers "Yes, I heard it"). Without
them (the CI browser job), step 4 must fail with the `make models` fix and the steps that need
the models must be skipped, which is exactly what a user on a fresh install should see.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.voice.models import have_piper, have_whisper
from tests.browser.conftest import LiveServer

pytestmark = pytest.mark.browser

SPEECH = Path(__file__).resolve().parents[1] / "fixtures" / "audio" / "time_left.wav"


def test_audio_check_page(live_server: LiveServer, browser_factory: Any) -> None:
    b = browser_factory(SPEECH)
    page = b.new_context(permissions=["microphone"]).new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{live_server.url}/audio-check")
    page.get_by_role("button", name="Start the check").click()
    models = have_whisper() and have_piper()
    if models:
        page.get_by_role("button", name="Yes, I heard it").click(timeout=90_000)
    page.get_by_role("button", name="Run again").wait_for(timeout=90_000)
    steps = page.locator(".check-step")
    status = [s.locator(".badge").inner_text() for s in steps.all()]
    text = "\n".join(s.inner_text() for s in steps.all())
    assert status[:3] == ["Passed", "Passed", "Passed"], text
    if models:
        assert status == ["Passed"] * 7, text
        assert "Heard:" in text
    else:
        assert status[3] == "Failed" and "make models" in text, text
        assert status[4:] == ["Skipped"] * 3, text
    assert errors == []
