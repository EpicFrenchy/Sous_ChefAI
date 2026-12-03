"""The whole product in real Chromium, with a fake camera (a .y4m file) and a fake microphone.

Main flow: sign up → import a local fixture page ("Jemma's Apple Pie") → the duplicate warning
against the seeded Apple Pie → add it as a genuinely different recipe → pick it in Record →
setup check → run the whole simulated session → review → download video and timeline → save →
back on Home. Plus: two browser profiles see each other's recipes after a sync poll, and
"Apple Crumble" is added without any duplicate flow. axe-core checks every screen on the way.
"""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.api.main import create_app
from app.config import REPO_ROOT, Settings
from tests.browser.conftest import LiveServer

pytestmark = pytest.mark.browser

FIXTURES = REPO_ROOT / "data" / "fixtures" / "import"
AXE = REPO_ROOT / "frontend" / "node_modules" / "axe-core" / "axe.min.js"
PASSWORD = "correct horse battery"


@pytest.fixture
def fixture_site() -> Iterator[str]:
    """The import fixture pages on a local HTTP server (robots.txt: 404, so allowed)."""

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

    handler = functools.partial(Quiet, directory=str(FIXTURES))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def product_server(frontend_built: Path, tmp_path: Path) -> Iterator[LiveServer]:
    """The app on a fresh database (seeded), plain-HTTP cookies, local imports allowed."""
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'e2e.db'}",
        jwt_secret="e2e-" + "x" * 40,
        cookie_secure=False,
        seed=True,
        import_allow_private=True,
        session_log_dir=tmp_path / "logs",
        upload_dir=tmp_path / "uploads",
        auth_rate_per_min=1000,
    )
    with LiveServer(create_app(settings=settings)) as s:
        yield s


@pytest.fixture(scope="module")
def fake_video(tmp_path_factory: pytest.TempPathFactory) -> Path | None:
    """A short synthetic clip for --use-file-for-fake-video-capture (None without ffmpeg)."""
    if shutil.which("ffmpeg") is None:
        return None
    out = tmp_path_factory.mktemp("video") / "kitchen.y4m"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=15",
         "-t", "4", "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )  # fmt: skip
    return out


def launch(browser_factory: Any, fake_video: Path | None) -> Any:
    return browser_factory(fake_video=fake_video)


def axe(page: Any, screen: str) -> None:
    """No serious or critical axe-core violations on this screen."""
    if not AXE.exists():
        pytest.skip("axe-core not installed (cd frontend && npm ci)")
    page.add_script_tag(path=str(AXE))
    result = page.evaluate(
        """async () => (await axe.run(document, {resultTypes: ['violations']})).violations
             .filter(v => v.impact === 'serious' || v.impact === 'critical')
             .map(v => ({id: v.id, impact: v.impact, help: v.help,
                         nodes: v.nodes.slice(0, 3).map(n => n.target.join(' '))}))"""
    )
    assert result == [], f"axe on {screen}: {json.dumps(result, indent=1)}"


def sign_up(page: Any, base: str, email: str) -> None:
    page.goto(f"{base}/signup")
    axe(page, "sign up")
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()
    page.get_by_role("heading", name="Past recordings").wait_for()


def import_link(page: Any, url: str) -> None:
    page.get_by_role("button", name="Add recipe").click()
    page.get_by_label("Recipe link").fill(url)
    page.get_by_role("button", name="Import").click()
    page.get_by_role("heading", name="Check the recipe").wait_for(timeout=20000)


def test_full_product_flow(
    product_server: LiveServer, fixture_site: str, browser_factory: Any, fake_video: Path | None
) -> None:
    base = product_server.url
    b = launch(browser_factory, fake_video)
    ctx = b.new_context(
        viewport={"width": 1280, "height": 800},
        permissions=["camera", "microphone"],
        accept_downloads=True,
    )
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    sign_up(page, base, "cook@example.com")
    axe(page, "home")

    # Import Jemma's Apple Pie: the duplicate warning against the seeded Apple Pie.
    import_link(page, f"{fixture_site}/jemmas_apple_pie.html")
    assert page.get_by_text("Auto-generated, please check").count() >= 1
    axe(page, "draft editor")
    page.get_by_role("button", name="Save to shared recipes").click()
    page.get_by_text("This recipe is already in the shared list.").wait_for()
    assert page.get_by_text("we ignored").count() == 1
    page.get_by_role("region", name="Already in the list").get_by_text("apples").first.wait_for()
    axe(page, "duplicate view")
    page.get_by_label("It's genuinely different").check()
    page.get_by_label("Distinguishing name (required)").fill("Apple Pie (Jemma's deep dish)")
    page.get_by_role("button", name="Add as a different recipe").click()
    page.get_by_text("is in the shared recipes").wait_for()
    page.get_by_role("button", name="Done", exact=True).click()
    page.get_by_role("link", name="Apple Pie (Jemma's deep dish)").wait_for()

    # Record it: picker → overview → setup check → live → review.
    page.get_by_role("link", name="Record", exact=True).click()
    page.get_by_role("heading", name="What are you cooking?").wait_for()
    page.get_by_label("Search recipes").fill("deep dish")
    page.locator(".pick-item", has_text="deep dish").click()
    page.get_by_role("button", name="Continue").wait_for()
    axe(page, "overview")
    rid = page.url.rsplit("/", 1)[-1]
    page.goto(f"{base}/record/setup/{rid}?vision=simulated&autopilot=full&speed=20&fast=1")
    start = page.get_by_role("button", name="Start cooking")
    start.wait_for(timeout=15000)
    axe(page, "setup check")
    start.click()
    page.locator(".step-card").wait_for()
    page.get_by_text("Recording").first.wait_for(timeout=15000)
    axe(page, "live cooking")
    review = page.get_by_role("button", name="Review the session")
    review.wait_for(timeout=240000)
    review.click()

    page.locator(".player video").wait_for(timeout=30000)
    page.locator(".summary").wait_for(timeout=30000)
    page.locator(".tick").first.wait_for(timeout=15000)
    assert page.locator(".tl-item").count() >= 5
    axe(page, "review")
    with page.expect_download() as d:
        page.get_by_role("button", name="Download timeline").click()
    sidecar = json.loads(Path(d.value.path()).read_text())
    assert sidecar["format"] == "sous-chef-session-timeline/1" and sidecar["markers"]
    page.get_by_label("Name").fill("Deep dish, first try")
    page.get_by_role("button", name="Save recording").click()
    page.get_by_text("Recording saved").wait_for()
    with page.expect_download() as d2:
        page.get_by_role("button", name="Download video").click()
    assert d2.value.suggested_filename.endswith((".webm", ".mp4"))
    assert Path(d2.value.path()).stat().st_size > 1000

    page.get_by_role("button", name="Done", exact=True).click()
    card = page.get_by_role("article", name="Deep dish, first try")
    card.wait_for()
    card.locator("img").wait_for(timeout=10000)  # the thumbnail

    # Settings and profile screens.
    page.get_by_role("link", name="Settings").click()
    page.get_by_role("heading", name="Settings").wait_for()
    axe(page, "settings")
    page.get_by_role("link", name="Manage containers and print tags").click()
    page.get_by_role("heading", name="Containers", exact=True).wait_for()
    page.get_by_role("list", name="Tags the camera reads").wait_for()
    axe(page, "containers")
    page.goto(f"{base}/camera-test")
    page.get_by_role("heading", name="Camera test").wait_for()
    page.get_by_role("status").filter(has_text="Nothing detected").wait_for(timeout=20000)
    axe(page, "camera test")
    page.goto(f"{base}/profile")
    page.get_by_role("heading", name="Profile").wait_for()
    axe(page, "profile")
    assert errors == []


def test_two_profiles_share_recipes(
    product_server: LiveServer, fixture_site: str, browser_factory: Any
) -> None:
    base = product_server.url
    b = browser_factory()
    a = b.new_context(viewport={"width": 1280, "height": 800}).new_page()
    c = b.new_context(viewport={"width": 390, "height": 844}).new_page()  # a phone
    sign_up(a, base, "alex@example.com")
    sign_up(c, base, "casey@example.com")
    axe(c, "home (phone)")

    # Casey adds Apple Crumble: no duplicate flow, even though Apple Pie exists.
    tabs = c.locator(".tabbar")
    tabs.wait_for()
    tabs.get_by_role("button", name="Recipes").click()
    import_link(c, f"{fixture_site}/apple_crumble.html")
    c.get_by_role("button", name="Save to shared recipes").click()
    c.get_by_text("is in the shared recipes").wait_for()
    assert c.get_by_text("already in the shared list").count() == 0
    assert c.get_by_text("might already be").count() == 0
    c.get_by_role("button", name="Done", exact=True).click()

    # Alex's list picks it up on the next sync poll (here: the sync button).
    a.get_by_role("link", name="Apple Crumble").wait_for(state="detached", timeout=1000)
    a.get_by_role("button", name="Sync now").click()
    a.get_by_role("link", name="Apple Crumble").wait_for(timeout=10000)

    # And the other way round: Alex hits the duplicate flow for Jemma's pie and discards it.
    import_link(a, f"{fixture_site}/jemmas_apple_pie.html")
    a.get_by_role("button", name="Save to shared recipes").click()
    a.get_by_text("This recipe is already in the shared list.").wait_for()
    a.get_by_role("button", name="Discard mine").click()
    a.get_by_text("Discarded").wait_for()
    assert a.get_by_role("link", name="Jemma").count() == 0
