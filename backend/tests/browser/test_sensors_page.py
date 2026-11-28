"""H8: the sensor dashboard renders and updates in real Chromium on simulated data."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.browser


def test_sensor_dashboard_updates(live_server, browser_factory) -> None:  # type: ignore[no-untyped-def]
    browser = browser_factory()
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{live_server.url}/sensors.html?mode=sim&speed=0&until=40")
    page.wait_for_function("Number(document.body.dataset.updates || 0) > 20", timeout=30000)
    page.wait_for_function(
        "document.getElementById('preview').src.startsWith('data:image/jpeg')", timeout=30000
    )
    assert page.inner_text("#step").startswith("Step ")
    assert page.inner_text("#net") != "–"
    assert page.inner_text("#speech")  # engine speech is listed
    assert not errors, errors
