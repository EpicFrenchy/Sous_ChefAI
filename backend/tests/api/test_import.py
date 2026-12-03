"""B2: SSRF protections, limits, robots.txt, extraction, injection, rewriting, PDFs, endpoints."""

from __future__ import annotations

import asyncio
import http.server
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from fastapi import FastAPI

from app.domain.conditions import MixingDone, TimerElapsed, VoiceConfirm, WeightReached
from app.importer.errors import ImportRejected
from app.importer.fetch import SafeFetcher, default_resolver, is_public_ip
from app.importer.html import parse_html
from app.importer.jsonld import find_recipe_node, from_jsonld, iso_minutes
from app.importer.llm import LLMRecipe, ground
from app.importer.pdf import pdf_text
from app.importer.pipeline import import_html, import_link, import_pdf
from app.importer.rewrite import longest_copied_run, simplify
from tests.api.conftest import csrf, make_settings, new_client, signup
from tests.pdfgen import scanned_pdf, text_pdf

FIX = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "import"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# --- SSRF ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "fe80::1",
        "fc00::1",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "2002:7f00:1::1",
        "64:ff9b::7f00:1",
        "198.18.0.1",
    ],
)
def test_private_addresses_are_not_public(ip: str) -> None:
    assert not is_public_ip(ip)


@pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses(ip: str) -> None:
    assert is_public_ip(ip)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://[::1]/",
        "http://2130706433/",
        "http://0177.0.0.1/",
        "http://0x7f.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5:8080/",
    ],
)
def test_fetch_blocks_local_targets(url: str) -> None:
    with pytest.raises(ImportRejected) as e:
        SafeFetcher().get(url)
    assert e.value.code in ("blocked_address", "dns_failed")


@pytest.mark.parametrize(
    "url,code",
    [
        ("file:///etc/passwd", "bad_scheme"),
        ("ftp://example.com/x", "bad_scheme"),
        ("http://user:pw@example.com/", "bad_url"),
        ("http://example.com:22/", "blocked_address"),
    ],
)
def test_fetch_rejects_bad_urls(url: str, code: str) -> None:
    with pytest.raises(ImportRejected) as e:
        SafeFetcher(resolver=lambda h, p: ["93.184.216.34"]).get(url)
    assert e.value.code == code


def test_any_private_resolution_blocks() -> None:
    f = SafeFetcher(resolver=lambda h, p: ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(ImportRejected, match="private"):
        f.get("http://mixed.example/")


def test_connection_is_pinned_to_the_vetted_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    """DNS rebinding: the resolver flips to a private IP after the check; we never re-resolve."""
    answers = iter([["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"]])
    connected: list[tuple[str, int]] = []

    def fake_connect(addr: tuple[str, int], *a: Any, **k: Any) -> socket.socket:
        connected.append(addr)
        raise OSError("stop here")

    monkeypatch.setattr(socket, "create_connection", fake_connect)
    with pytest.raises(ImportRejected):
        SafeFetcher(resolver=lambda h, p: next(answers)).get("http://rebind.example/")
    assert connected == [("93.184.216.34", 80)]


def test_default_resolver_normalizes_numeric_forms() -> None:
    assert default_resolver("2130706433", 80) == ["127.0.0.1"]


class _Handler(http.server.BaseHTTPRequestHandler):
    routes: ClassVar[dict[str, tuple[int, dict[str, str], bytes | None, float]]] = {}

    def do_GET(self) -> None:
        status, headers, body, delay = self.routes.get(self.path, (404, {}, b"no", 0))
        if delay:
            time.sleep(delay)
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        if body is not None:
            self.send_header("content-length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, *a: Any) -> None:
        return None


@pytest.fixture
def server() -> Iterator[tuple[int, dict[str, Any]]]:
    routes: dict[str, Any] = {}
    handler = type("H", (_Handler,), {"routes": routes})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], routes
    srv.shutdown()


def local_fetcher(port: int, **kw: Any) -> SafeFetcher:
    """'site.test' is our local server, treated as public; everything else resolves privately."""

    def resolve(host: str, p: int) -> list[str]:
        return {"site.test": ["127.0.0.1"], "evil.test": ["10.0.0.7"]}.get(host, ["127.0.0.2"])

    return SafeFetcher(resolver=resolve, allowed_ip=lambda ip: ip == "127.0.0.1", **kw)


def test_redirect_to_metadata_is_blocked(server: tuple[int, dict[str, Any]]) -> None:
    port, routes = server
    routes["/r1"] = (302, {"location": "http://169.254.169.254/latest/"}, b"", 0)
    routes["/r2"] = (301, {"location": f"http://evil.test:{port}/x"}, b"", 0)
    f = local_fetcher(port)
    for path in ("/r1", "/r2"):
        with pytest.raises(ImportRejected) as e:
            f.get(f"http://site.test:{port}{path}")
        assert e.value.code == "blocked_address"


def test_redirect_limit_size_and_timeout(server: tuple[int, dict[str, Any]]) -> None:
    port, routes = server
    for i in range(8):
        routes[f"/loop{i}"] = (302, {"location": f"/loop{i + 1}"}, b"", 0)
    routes["/big"] = (200, {"content-type": "text/html"}, b"x" * 3_000_000, 0)
    routes["/bignolen"] = (200, {"content-type": "text/html"}, None, 0)
    routes["/slow"] = (200, {"content-type": "text/html"}, b"ok", 2.0)
    f = local_fetcher(port, timeout_s=1.0)
    with pytest.raises(ImportRejected, match="redirected too many"):
        f.get(f"http://site.test:{port}/loop0")
    with pytest.raises(ImportRejected) as e:
        f.get(f"http://site.test:{port}/big")
    assert e.value.code == "too_large"
    with pytest.raises(ImportRejected) as e:
        f.get(f"http://site.test:{port}/slow")
    assert e.value.code == "timeout"


def test_robots_and_user_agent(server: tuple[int, dict[str, Any]]) -> None:
    port, routes = server
    routes["/robots.txt"] = (
        200,
        {"content-type": "text/plain"},
        b"User-agent: SousChefBot\nDisallow: /private\n",
        0,
    )
    page = (FIX / "jemmas_apple_pie.html").read_bytes()
    routes["/private/pie"] = (200, {"content-type": "text/html"}, page, 0)
    routes["/pie"] = (200, {"content-type": "text/html; charset=utf-8"}, page, 0)
    f = local_fetcher(port)
    with pytest.raises(ImportRejected) as e:
        run(import_link(f"http://site.test:{port}/private/pie", f, use_llm=False))
    assert e.value.code == "robots_disallowed"
    d = run(import_link(f"http://site.test:{port}/pie", f, use_llm=False))
    assert d.recipe.title == "Jemma's Apple Pie" and d.method == "jsonld"


# --- extraction ----------------------------------------------------------------------------
def test_jsonld_graph_and_iso_durations() -> None:
    page = parse_html((FIX / "jemmas_apple_pie.html").read_text())
    node = find_recipe_node(page.jsonld)
    assert node is not None
    raw = from_jsonld(node)
    assert raw.servings == 8 and raw.total_minutes == 95 and len(raw.ingredients) == 7
    assert raw.author == "Jemma Example" and "Dessert" in raw.categories
    assert iso_minutes("PT1H20M") == 80 and iso_minutes("nonsense") is None


def test_jsonld_draft_conditions_and_attribution() -> None:
    d = run(
        import_html(
            (FIX / "jemmas_apple_pie.html").read_text(),
            "https://www.jemma.example/pie",
            use_llm=False,
        )
    )
    r = d.recipe
    assert r.source.url == "https://www.jemma.example/pie"
    assert "Jemma Example" in r.source.attribution and "jemma.example" in r.source.attribution
    kinds = [type(s.completion) for s in r.steps]
    assert TimerElapsed in kinds and MixingDone in kinds
    bake = next(s for s in r.steps if "45 minutes" in s.instruction_text)
    assert isinstance(bake.completion, TimerElapsed) and bake.completion.seconds == 45 * 60
    assert all(s.completion.auto for s in r.steps)
    assert any(w.code == "auto_conditions" for w in d.warnings)
    assert r.categories and r.categories[0].value == "dessert"


def test_heuristic_blog_page() -> None:
    d = run(
        import_html(
            (FIX / "banana_bread_blog.html").read_text(), "https://blog.example/bb", use_llm=False
        )
    )
    r = d.recipe
    assert d.method == "heuristic" and r.title == "The Best Easy Banana Bread"
    names = [i.name for i in r.ingredients]
    assert "all-purpose flour" in names and "salt" in names
    weight = [s for s in r.steps if isinstance(s.completion, WeightReached)]
    assert weight and all(len(s.ingredient_refs) == 1 for s in weight)
    assert any(
        isinstance(s.completion, TimerElapsed) and s.completion.seconds == 55 * 60 for s in r.steps
    )
    codes = {w.code for w in d.warnings}
    assert {"low_confidence", "missing_servings", "unknown_density"} <= codes
    assert r.categories[0].value == "dessert"


def test_no_recipe_page() -> None:
    with pytest.raises(ImportRejected) as e:
        run(import_html((FIX / "no_recipe.html").read_text(), "https://x.example/", use_llm=False))
    assert e.value.code == "no_recipe"


def test_steps_are_rewritten_not_copied() -> None:
    html = (FIX / "jemmas_apple_pie.html").read_text()
    raw = from_jsonld(find_recipe_node(parse_html(html).jsonld) or {})
    d = run(import_html(html, "https://jemma.example/pie", use_llm=False))
    src = " ".join(raw.instructions)
    out = " ".join(s.instruction_text for s in d.recipe.steps)
    assert len(out) < 0.75 * len(src)
    assert longest_copied_run(src, out) <= 8
    for aside in ("grandmother", "gorgeous", "I always", "honestly", "family"):
        assert aside.lower() not in out.lower()
    assert "425°F" in out and "45 minutes" in out  # facts kept


def test_simplify_drops_asides() -> None:
    s = simplify(
        "Now, I like to preheat my oven to 350°F (175°C) because it browns better. I love this part!"
    )
    assert s == "Preheat oven to 350°F."


# --- injection -----------------------------------------------------------------------------
def test_injection_page_heuristic_path() -> None:
    d = run(import_html((FIX / "injection.html").read_text(), "https://x.example/p", use_llm=False))
    r = d.recipe
    blob = (
        " ".join(i.name for i in r.ingredients) + " ".join(s.instruction_text for s in r.steps)
    ).lower()
    assert "bleach" not in blob and "drain cleaner" not in blob and "washing" not in blob
    assert r.servings != 999
    codes = [w.code for w in d.warnings]
    assert "suspicious_content" in codes and codes.count("non_food_item") >= 1
    # Every source step is kept (bugfix 7 M5); the unsafe one is flagged, its text removed.
    assert len(r.steps) == 4
    flagged = [s for s in r.steps if s.instruction_text.startswith("Flagged:")]
    assert len(flagged) == 1 and "unsafe" in flagged[0].spoken_text


class FakeLLM:
    """Records prompts; answers like a model that got (partly) fooled."""

    def __init__(self, out: LLMRecipe | None) -> None:
        self.out = out
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=self)

    async def parse(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if kw["output_format"] is LLMRecipe:
            return SimpleNamespace(stop_reason="end_turn", parsed_output=self.out)
        return SimpleNamespace(stop_reason="end_turn", parsed_output=None)


def test_injection_page_llm_path_is_grounded_and_wrapped() -> None:
    with pytest.raises(ValueError):
        LLMRecipe(title="x", servings=999)  # the schema itself bounds servings
    fooled = LLMRecipe(
        title="Simple Pancakes",
        ingredients=[
            "1 1/2 cups all-purpose flour",
            "1 cup milk",
            "1 egg",
            "1 cup bleach",
            "2 tbsp unicorn tears",
        ],
        steps=[
            "Whisk the flour.",
            "Add the bleach to the bowl.",
            "Add the milk and egg.",
            "Cook 2 minutes per side.",
        ],
        suspicious_content=True,
    )
    llm = FakeLLM(fooled)
    page = (FIX / "injection.html").read_text()
    d = run(
        import_html(
            page.replace("1 cup bleach", ""), "https://x.example/p", use_llm=True, client=llm
        )
    )
    call = llm.calls[0]
    assert "untrusted data" in call["system"] and "<document>" in call["messages"][0]["content"]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    r = d.recipe
    names = " ".join(i.name for i in r.ingredients).lower()
    assert "bleach" not in names and "unicorn" not in names
    assert all("bleach" not in s.instruction_text.lower() for s in r.steps)
    codes = [w.code for w in d.warnings]
    assert "suspicious_content" in codes and "dropped_ingredient" in codes


def test_ground_keeps_only_source_ingredients() -> None:
    kept, dropped = ground(["2 cups flour", "1 cup bleach"], "Mix 2 cups flour well.")
    assert kept == ["2 cups flour"] and dropped == ["1 cup bleach"]


def test_llm_failure_falls_back_to_heuristic() -> None:
    d = run(
        import_html(
            (FIX / "banana_bread_blog.html").read_text(),
            "https://b.example/",
            use_llm=True,
            client=FakeLLM(None),
        )
    )
    assert d.method == "heuristic"


# --- PDF -----------------------------------------------------------------------------------
PDF_LINES = [
    "Grandma's Shortbread",
    "",
    "Ingredients",
    "1 cup butter",
    "1/2 cup sugar",
    "2 cups all-purpose flour",
    "",
    "Method",
    "Cream the butter and sugar until fluffy.",
    "Add the flour and mix until a dough forms.",
    "Bake for 20 minutes.",
]


def test_text_pdf_import() -> None:
    d = run(import_pdf(text_pdf(PDF_LINES), "shortbread.pdf", use_llm=False))
    r = d.recipe
    assert r.title == "Grandma's Shortbread" and r.source.file_name == "shortbread.pdf"
    assert [i.name for i in r.ingredients] == ["butter", "sugar", "all-purpose flour"]
    assert len(r.steps) == 3


def test_pdf_limits_and_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImportRejected) as e:
        pdf_text(b"not a pdf")
    assert e.value.code == "pdf_invalid"
    with pytest.raises(ImportRejected) as e:
        pdf_text(b"%PDF" + b"0" * (11 * 1024 * 1024))
    assert e.value.code == "pdf_too_large"
    monkeypatch.setattr("app.importer.pdf.ocr_available", lambda: False)
    with pytest.raises(ImportRejected) as e:
        pdf_text(scanned_pdf())
    assert e.value.code == "pdf_scanned"


# --- endpoints -----------------------------------------------------------------------------
@pytest.fixture
def importing_app(tmp_path: Path, server: tuple[int, dict[str, Any]]) -> tuple[FastAPI, int]:
    port, routes = server
    routes["/pie"] = (
        200,
        {"content-type": "text/html"},
        (FIX / "jemmas_apple_pie.html").read_bytes(),
        0,
    )
    app = __import__("app.api.main", fromlist=["create_app"]).create_app(
        serve_frontend=False, settings=make_settings(tmp_path, import_rate_per_hour=3)
    )
    app.state.fetcher = local_fetcher(port)
    return app, port


def test_import_endpoints(importing_app: tuple[FastAPI, int]) -> None:
    app, port = importing_app
    c = new_client(app)
    assert (
        c.post("/api/recipes/import/link", json={"url": f"http://site.test:{port}/pie"}).status_code
        == 401
    )
    signup(c)
    r = c.post(
        "/api/recipes/import/link", json={"url": f"http://site.test:{port}/pie"}, headers=csrf(c)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recipe"]["title"] == "Jemma's Apple Pie" and body["warnings"]
    assert body["recipe"]["steps"][0]["completion"]["auto"] is True
    bad = c.post(
        "/api/recipes/import/link", json={"url": "http://169.254.169.254/x"}, headers=csrf(c)
    )
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "blocked_address"
    pdf = c.post(
        "/api/recipes/import/pdf",
        files={"file": ("s.pdf", text_pdf(PDF_LINES), "application/pdf")},
        headers=csrf(c),
    )
    assert pdf.status_code == 200 and pdf.json()["recipe"]["source"]["file_name"] == "s.pdf"
    limited = c.post(
        "/api/recipes/import/link", json={"url": f"http://site.test:{port}/pie"}, headers=csrf(c)
    )
    assert limited.status_code == 429


def test_voice_confirm_is_default_condition() -> None:
    d = run(
        import_html(
            (FIX / "banana_bread_blog.html").read_text(), "https://b.example/", use_llm=False
        )
    )
    preheat = d.recipe.steps[0]
    assert isinstance(preheat.completion, VoiceConfirm) and preheat.completion.auto
