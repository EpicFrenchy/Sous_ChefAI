"""Import entry points: a link or a PDF -> ``Draft`` (draft recipe + warnings).

Order for links: robots.txt -> safe fetch -> (PDF? -> PDF path) -> schema.org JSON-LD ->
LLM extraction (if configured) -> heuristic sections. Instructions are always rewritten (LLM if
configured, else the deterministic simplifier). Text that looks like an attempt to instruct an AI
is flagged as a warning and never acted on.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from app import llm
from app.importer import llm as llm_extract
from app.importer.errors import ImportRejected
from app.importer.fetch import SafeFetcher
from app.importer.heuristic import extract_heuristic
from app.importer.html import parse_html
from app.importer.jsonld import find_recipe_node, from_jsonld
from app.importer.normalize import Draft, Warning_, build_draft
from app.importer.pdf import pdf_text
from app.importer.raw import RawRecipe
from app.importer.rewrite import simplify

SUSPICIOUS = re.compile(
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above) instructions|system prompt|"
    r"you are (?:an? )?(?:ai|assistant|language model)|disregard (?:the )?(?:above|previous)|"
    r"\bassistant\s*:|new instructions\s*:|do not tell the user",
    re.I,
)


def _site(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


async def _finish(
    raw: RawRecipe,
    source_text: str,
    *,
    url: str | None,
    file_name: str | None,
    use_llm: bool,
    client: Any | None,
    extra: list[Warning_],
) -> Draft:
    rewritten: list[str] | None = None
    if use_llm and raw.method != "llm":
        rewritten = await llm_extract.rewrite_steps(raw.instructions, client)
    if rewritten is None:
        rewritten = (
            [simplify(s) for s in raw.instructions] if raw.method != "llm" else raw.instructions
        )
    draft = build_draft(
        raw, rewritten, url=url, file_name=file_name, site=_site(url) if url else ""
    )
    if SUSPICIOUS.search(source_text):
        extra.append(
            Warning_(
                "suspicious_content",
                "The source contains text addressed to an AI assistant. It was "
                "ignored; please check the recipe carefully.",
                "source",
            )
        )
    draft.warnings[:0] = extra
    return draft


async def _from_text(
    text: str,
    title: str,
    *,
    url: str | None,
    file_name: str | None,
    use_llm: bool,
    client: Any | None,
) -> Draft:
    extra: list[Warning_] = []
    raw: RawRecipe | None = None
    if use_llm:
        got = await llm_extract.extract(text, title, client)
        if got is not None:
            raw, suspicious, dropped = got
            if suspicious:
                extra.append(
                    Warning_(
                        "suspicious_content",
                        "The source contains text addressed to an AI assistant. It was ignored.",
                        "source",
                    )
                )
            for d in dropped:
                extra.append(
                    Warning_(
                        "dropped_ingredient",
                        f"“{d}” isn't in the source text, so it was left out.",
                        "ingredients",
                    )
                )
    if raw is None:
        raw = extract_heuristic(text, title)
    if raw is None:
        raise ImportRejected(
            "no_recipe",
            "Couldn't find a recipe there. Look for a page with an ingredients list and steps.",
        )
    return await _finish(
        raw, text, url=url, file_name=file_name, use_llm=use_llm, client=client, extra=extra
    )


async def import_html(
    html: str, url: str, *, use_llm: bool | None = None, client: Any | None = None
) -> Draft:
    """A fetched page -> draft."""
    use = llm.available() if use_llm is None else use_llm
    page = parse_html(html)
    node = find_recipe_node(page.jsonld)
    if node is not None:
        raw = from_jsonld(node)
        if raw.ingredients and raw.instructions:
            return await _finish(
                raw,
                page.text + " " + " ".join(raw.instructions),
                url=url,
                file_name=None,
                use_llm=use,
                client=client,
                extra=[],
            )
    return await _from_text(
        page.text, page.h1 or page.title, url=url, file_name=None, use_llm=use, client=client
    )


async def import_link(
    url: str,
    fetcher: SafeFetcher,
    *,
    use_llm: bool | None = None,
    client: Any | None = None,
    check_robots: bool = True,
) -> Draft:
    """Fetch and import a link."""
    if check_robots and not fetcher.robots_allowed(url):
        raise ImportRejected(
            "robots_disallowed",
            "That site asks automated tools not to read this page "
            "(robots.txt). Try a PDF or another source.",
        )
    res = fetcher.get(url)
    if res.status >= 400:
        raise ImportRejected("http_error", f"The site returned an error ({res.status}).")
    ctype = res.content_type.lower()
    if "pdf" in ctype or res.body.startswith(b"%PDF"):
        name = urlsplit(res.url).path.rsplit("/", 1)[-1] or "recipe.pdf"
        return await import_pdf(res.body, name, use_llm=use_llm, client=client, url=res.url)
    if "html" not in ctype and "xml" not in ctype and not res.body.lstrip()[:1] == b"<":
        raise ImportRejected("not_html", "That link isn't a web page or a PDF.")
    return await import_html(res.text, res.url, use_llm=use_llm, client=client)


async def import_pdf(
    data: bytes,
    file_name: str,
    *,
    use_llm: bool | None = None,
    client: Any | None = None,
    url: str | None = None,
) -> Draft:
    """A PDF -> draft."""
    use = llm.available() if use_llm is None else use_llm
    text, used_ocr = pdf_text(data)
    title = next((ln.strip() for ln in text.splitlines() if ln.strip()), file_name)
    draft = await _from_text(
        text, title, url=url, file_name=None if url else file_name, use_llm=use, client=client
    )
    if used_ocr:  # pragma: no cover - needs tesseract
        draft.warnings.insert(
            0, Warning_("ocr", "Text was read with OCR; check every amount.", "source")
        )
    return draft
