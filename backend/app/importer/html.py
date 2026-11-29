"""HTML helpers: visible text, title, and JSON-LD blocks (stdlib ``html.parser``, no JS)."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any

_SKIP = {
    "script",
    "style",
    "noscript",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "svg",
    "template",
    "iframe",
    "button",
}
_BLOCK = {
    "p",
    "div",
    "li",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "tr",
    "section",
    "article",
    "ul",
    "ol",
    "table",
}


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False
        self._h1: list[str] = []
        self._in_h1 = False
        self.jsonld: list[str] = []
        self._ld: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._ld = []
            return
        if tag in _SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self._in_h1 = True
        if tag in _BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._ld is not None:
            self.jsonld.append("".join(self._ld))
            self._ld = None
            return
        if tag in _SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "h1":
            self._in_h1 = False
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._in_title:
            self.title += data
        if self._in_h1:
            self._h1.append(data)
        if not self.skip:
            self.parts.append(data)


class ParsedPage:
    """Text, title and JSON-LD of a page."""

    def __init__(self, text: str, title: str, h1: str, jsonld: list[Any]) -> None:
        self.text = text
        self.title = title
        self.h1 = h1
        self.jsonld = jsonld


def parse_html(html: str) -> ParsedPage:
    """Parse a page (never executes anything; malformed JSON-LD blocks are skipped)."""
    p = _Parser()
    p.feed(html)
    p.close()
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = "\n".join(line.strip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    blocks: list[Any] = []
    for raw in p.jsonld:
        try:
            blocks.append(json.loads(raw.strip()))
        except ValueError:
            continue
    return ParsedPage(text, p.title.strip(), " ".join(p._h1).strip(), blocks)
