"""Fixtures for real-browser tests: a live uvicorn server and Chromium with a fake microphone."""

from __future__ import annotations

import glob
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI

from app.api.main import FRONTEND_DIST, create_app


def chromium_path() -> str | None:
    """Preinstalled Chromium (cloud dev container) or None to use Playwright's own install."""
    env = os.environ.get("PW_CHROMIUM")
    if env:
        return env
    found = sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux64/chrome"))
    return found[-1] if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LiveServer:
    def __init__(self, app: FastAPI) -> None:
        self.port = _free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> LiveServer:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture
def frontend_built() -> Path:
    if not (FRONTEND_DIST / "debug.html").exists():
        pytest.skip("frontend not built (run `make fe-build`)")
    return FRONTEND_DIST


@pytest.fixture
def browser_factory() -> Iterator[object]:
    pw_mod = pytest.importorskip("playwright.sync_api")
    with pw_mod.sync_playwright() as pw:
        launched = []

        def launch(fake_audio: Path | None = None, fake_video: Path | None = None):  # type: ignore[no-untyped-def]
            args = [
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
            ]
            if fake_audio is not None:
                # A path ending in "%noloop" plays once instead of looping.
                args.append(f"--use-file-for-fake-audio-capture={fake_audio}")
            if fake_video is not None:
                args.append(f"--use-file-for-fake-video-capture={fake_video}")
            try:
                b = pw.chromium.launch(executable_path=chromium_path(), args=args)
            except Exception as e:  # pragma: no cover - environment-dependent
                pytest.skip(f"chromium unavailable: {e}")
            launched.append(b)
            return b

        yield launch
        for b in launched:
            b.close()


@pytest.fixture
def live_server(frontend_built: Path) -> Iterator[LiveServer]:
    with LiveServer(create_app()) as s:
        yield s
