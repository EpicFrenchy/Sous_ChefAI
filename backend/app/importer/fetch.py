"""SSRF-safe HTTP fetching for link imports.

Every hop (the first request and each redirect) goes through the same checks:

1. Scheme must be http or https; no credentials in the URL; port 80/443 or 1024-65535.
2. The host is resolved, and **every** resolved address must be public: private (10/8,
   172.16/12, 192.168/16, fc00::/7), loopback, link-local (169.254/16 incl. cloud metadata,
   fe80::/10), multicast, reserved, unspecified, CGNAT (100.64/10), and IPv4-mapped / 6to4 /
   NAT64 forms of those are rejected. Literal IPs in any notation (decimal, octal, hex) are
   normalized by the resolver and checked the same way.
3. The TCP connection is made to the **vetted IP** (not re-resolved), with the original host
   name for the Host header and TLS SNI/certificate check, so DNS rebinding between the check
   and the connect cannot redirect it.
4. Size (default 2 MB) and total time (default 10 s) limits while streaming; identity encoding
   only (no decompression bombs).
5. robots.txt for the site is honoured for our User-Agent (``robots_allowed``).

``allow_private`` is a test/dev-only escape hatch (``IMPORT_ALLOW_PRIVATE``); it is never set in
production configuration.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from app.importer.errors import ImportRejected

USER_AGENT = "SousChefBot/1.0 (+recipe import; a home cooking assistant)"
MAX_REDIRECTS = 5

Resolver = Callable[[str, int], list[str]]

_EXTRA_BLOCKED = [
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 (checked via embedded IPv4 too)
]


def default_resolver(host: str, port: int) -> list[str]:
    """All addresses for ``host`` (getaddrinfo also normalizes odd IPv4 notations)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ImportRejected("dns_failed", f"Couldn't find the site {host!r}.") from e
    return sorted({str(i[4][0]) for i in infos})


def is_public_ip(addr: str) -> bool:
    """Whether an address is safe to connect to."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        for embedded in (ip.ipv4_mapped, ip.sixtofour, ip.teredo[1] if ip.teredo else None):
            if embedded is not None and not is_public_ip(str(embedded)):
                return False
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            return is_public_ip(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False
    return not any(ip in net for net in _EXTRA_BLOCKED if net.version == ip.version)


@dataclass
class FetchResult:
    """A fetched document."""

    url: str
    status: int
    content_type: str
    body: bytes
    redirects: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """Body decoded (charset from the header, else UTF-8 with replacement)."""
        charset = "utf-8"
        for part in self.content_type.split(";"):
            if part.strip().lower().startswith("charset="):
                charset = part.split("=", 1)[1].strip().strip('"') or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, ip: str, port: int, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, ip: str, port: int, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]


@dataclass
class SafeFetcher:
    """Fetches public web pages only. ``resolver`` is injectable for tests."""

    max_bytes: int = 2 * 1024 * 1024
    timeout_s: float = 10.0
    resolver: Resolver = default_resolver
    allow_private: bool = False
    user_agent: str = USER_AGENT
    #: Address policy (tests substitute one to treat a local server as "public").
    allowed_ip: Callable[[str], bool] = is_public_ip

    def _vet(self, url: str) -> tuple[str, str, int, str, str]:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise ImportRejected("bad_scheme", "Only http and https links can be imported.")
        if parts.username or parts.password:
            raise ImportRejected("bad_url", "Links with a username or password aren't allowed.")
        host = parts.hostname
        if not host:
            raise ImportRejected("bad_url", "That doesn't look like a web address.")
        port = parts.port or (443 if scheme == "https" else 80)
        if port not in (80, 443) and not 1024 <= port <= 65535:
            raise ImportRejected("blocked_address", "That port isn't allowed.")
        addrs = self.resolver(host, port)
        if not addrs:
            raise ImportRejected("dns_failed", f"Couldn't find the site {host!r}.")
        if not self.allow_private and not all(self.allowed_ip(a) for a in addrs):
            raise ImportRejected(
                "blocked_address",
                "That address points to a private or local network, which imports can't reach.",
            )
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return scheme, host, port, addrs[0], path

    def get(
        self,
        url: str,
        accept: str = "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.5",
    ) -> FetchResult:
        """Fetch ``url`` following up to MAX_REDIRECTS redirects, each re-vetted."""
        deadline = time.monotonic() + self.timeout_s
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            scheme, host, port, ip, path = self._vet(current)
            left = deadline - time.monotonic()
            if left <= 0:
                raise ImportRejected("timeout", "The site took too long to respond.")
            cls = _PinnedHTTPSConnection if scheme == "https" else _PinnedHTTPConnection
            conn = cls(host, ip, port, timeout=min(left, self.timeout_s))
            try:
                conn.request(
                    "GET",
                    path,
                    headers={
                        "User-Agent": self.user_agent,
                        "Accept": accept,
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    },
                )
                resp = conn.getresponse()
                if resp.status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("location")
                    if not loc:
                        raise ImportRejected("http_error", "The site sent a broken redirect.")
                    current = urljoin(current, loc)
                    redirects.append(current)
                    continue
                declared = resp.getheader("content-length")
                if declared and declared.isdigit() and int(declared) > self.max_bytes:
                    raise ImportRejected("too_large", "That page is too large to import.")
                chunks: list[bytes] = []
                total = 0
                while True:
                    if time.monotonic() > deadline:
                        raise ImportRejected("timeout", "The site took too long to respond.")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ImportRejected("too_large", "That page is too large to import.")
                    chunks.append(chunk)
                return FetchResult(
                    current,
                    resp.status,
                    resp.getheader("content-type") or "",
                    b"".join(chunks),
                    redirects,
                )
            except TimeoutError as e:
                raise ImportRejected("timeout", "The site took too long to respond.") from e
            except (OSError, http.client.HTTPException) as e:
                if isinstance(e, ImportRejected):
                    raise
                raise ImportRejected("fetch_failed", f"Couldn't load that page ({e}).") from e
            finally:
                conn.close()
        raise ImportRejected("too_many_redirects", "The link redirected too many times.")

    def robots_allowed(self, url: str) -> bool:
        """robots.txt check for our User-Agent. A missing or unreadable robots.txt allows."""
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        try:
            res = SafeFetcher(
                max_bytes=256 * 1024,
                timeout_s=5.0,
                resolver=self.resolver,
                allow_private=self.allow_private,
                allowed_ip=self.allowed_ip,
            ).get(robots_url, "text/plain")
        except ImportRejected as e:
            if e.code == "blocked_address":
                raise
            return True
        if res.status >= 400:
            return True
        rp = RobotFileParser()
        rp.parse(res.text.splitlines())
        return rp.can_fetch(self.user_agent, url)
