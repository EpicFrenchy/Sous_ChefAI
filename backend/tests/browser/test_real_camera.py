"""Real-camera mode in real Chromium: the fake camera (a .y4m video) is streamed by the live
screen to the server's tag detector.

- An empty table (wood, glare, hands, a white box): "Looking for: all-purpose flour", the camera
  is receiving, and nothing is ever confirmed (no "detected ✓", no confirmation in the log).
- A flour container with its tag held up: confirmed, "All-purpose flour detected ✓".
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.api.main import create_app
from app.config import Settings
from app.vision.synthetic import empty_table_video, held_container_video, write_video
from tests.browser.conftest import LiveServer

pytestmark = pytest.mark.browser
PASSWORD = "correct horse battery"


def y4m(frames: list[Any], out: Path) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is needed to make the fake camera video")
    avi = out.with_suffix(".avi")
    write_video(frames, str(avi), fps=10)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(avi), "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )
    return out


@pytest.fixture
def server(frontend_built: Path, tmp_path: Path) -> Iterator[tuple[LiveServer, Settings]]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'cam.db'}",
        jwt_secret="cam-" + "x" * 40,
        cookie_secure=False,
        seed=True,
        session_log_dir=tmp_path / "logs",
        upload_dir=tmp_path / "uploads",
        auth_rate_per_min=1000,
    )
    with LiveServer(create_app(settings=settings)) as s:
        yield s, settings


def to_flour_step(browser_factory: Any, video: Path, base: str) -> tuple[Any, str]:
    b = browser_factory(fake_video=video)
    ctx = b.new_context(
        viewport={"width": 1280, "height": 800}, permissions=["camera", "microphone"]
    )
    r = ctx.request.post(
        f"{base}/api/auth/register", data={"email": "cam@example.com", "password": PASSWORD}
    )
    assert r.ok, r.text()
    page = ctx.new_page()
    rid = next(
        x["id"]
        for x in ctx.request.get(f"{base}/api/recipes").json()["items"]
        if "Pancakes" in x["title"]
    )
    page.goto(f"{base}/record/setup/{rid}")  # the defaults: real camera
    assert page.get_by_role("radio", name="Real camera").is_checked()
    page.get_by_role("button", name="Start cooking").or_(
        page.get_by_role("button", name="Continue with reduced capabilities")
    ).click(timeout=20_000)
    # The read-out comes first by default (bugfix 7 M6): skip it as a user would.
    page.get_by_text("The plan", exact=True).wait_for(timeout=20_000)
    page.get_by_role("button", name="Skip, start cooking").click()
    page.get_by_text("Step 1 of", exact=False).wait_for()
    page.get_by_role("button", name="Next").click()  # melted butter: confirmed by "done"
    page.get_by_role("heading", name="Looking for: all-purpose flour").wait_for(timeout=15_000)
    return page, page.url.rsplit("/", 1)[-1]


def confirmations(settings: Settings, sid: str) -> list[dict[str, Any]]:
    log = next(settings.session_log_dir.rglob(f"{sid}.jsonl"))
    out = []
    for line in log.read_text().splitlines():
        ev = json.loads(line).get("event", {})
        if ev.get("type") in ("ingredient_confirmed", "wrong_ingredient_shown"):
            out.append(ev)
    return out


def test_empty_table_is_never_confirmed(server: Any, browser_factory: Any, tmp_path: Path) -> None:
    (live, settings) = server
    video = y4m(empty_table_video(seconds=6, fps=10), tmp_path / "empty.y4m")
    page, sid = to_flour_step(browser_factory, video, live.url)
    time.sleep(8)  # 8 s of hands and a white box over the table
    assert page.get_by_text("Camera not receiving video").count() == 0  # frames do arrive
    assert page.get_by_text("detected ✓").count() == 0
    assert page.get_by_role("heading", name="Looking for: all-purpose flour").is_visible()
    assert page.get_by_text("SIMULATED camera").count() == 0
    page.get_by_role("button", name="End session").click()
    assert confirmations(settings, sid) == []


def test_flour_tag_is_confirmed(server: Any, browser_factory: Any, tmp_path: Path) -> None:
    (live, settings) = server
    # Marker 1 is the flour in data/containers.json (the pancake recipe's tag).
    video = y4m(held_container_video(1, seconds=6, start=0.5, side_px=110), tmp_path / "flour.y4m")
    page, sid = to_flour_step(browser_factory, video, live.url)
    page.get_by_text("All-purpose flour detected ✓").wait_for(timeout=20_000)
    page.locator(".tag-overlay polygon").first.wait_for(timeout=5_000)
    ev = confirmations(settings, sid)
    assert ev and ev[0]["type"] == "ingredient_confirmed"
    assert ev[0]["evidence"] == "camera" and ev[0]["marker_id"] == 1 and ev[0]["frames_seen"] >= 8


def _signed_in_page(browser_factory: Any, video: Path, base: str) -> Any:
    b = browser_factory(fake_video=video)
    ctx = b.new_context(viewport={"width": 1280, "height": 800}, permissions=["camera"])
    r = ctx.request.post(
        f"{base}/api/auth/register", data={"email": "ct@example.com", "password": PASSWORD}
    )
    assert r.ok, r.text()
    return ctx.new_page()


def test_camera_test_page_outlines_a_tag(server: Any, browser_factory: Any, tmp_path: Path) -> None:
    (live, _settings) = server
    video = y4m(held_container_video(1, seconds=6, start=0.3, side_px=110), tmp_path / "ct.y4m")
    page = _signed_in_page(browser_factory, video, live.url)
    page.goto(f"{live.url}/camera-test")
    page.get_by_role("heading", name="Camera test").wait_for()
    page.get_by_role("status").filter(has_text="Detected: #1").wait_for(timeout=20_000)
    page.locator(".tag-overlay polygon").first.wait_for(timeout=5_000)
    assert "fps" in page.locator(".stats").inner_text()


def test_camera_test_page_empty_table(server: Any, browser_factory: Any, tmp_path: Path) -> None:
    (live, _settings) = server
    video = y4m(empty_table_video(seconds=6, fps=10), tmp_path / "ct_empty.y4m")
    page = _signed_in_page(browser_factory, video, live.url)
    page.goto(f"{live.url}/camera-test")
    page.get_by_role("status").filter(has_text="Nothing detected").wait_for(timeout=20_000)
    time.sleep(4)
    assert page.locator(".tag-overlay polygon").count() == 0
    assert page.get_by_text("Detected:").count() == 0
