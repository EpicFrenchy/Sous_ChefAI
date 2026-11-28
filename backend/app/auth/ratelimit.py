"""In-process sliding-window rate limiter.

Keyed by bucket and caller (IP or user id). It lives in one process, which is correct for a
single API worker; several workers would each count separately (documented in README/deploy).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from fastapi import HTTPException, Request


class RateLimiter:
    """``hit(bucket, key, limit, window_s)`` raises 429 when over the limit."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self.now = now
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def hit(self, bucket: str, key: str, limit: int, window_s: float) -> None:
        """Record one call; raise HTTP 429 with Retry-After if over the limit."""
        t = self.now()
        q = self._hits.setdefault((bucket, key), deque())
        while q and q[0] <= t - window_s:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(q[0] + window_s - t) + 1)
            raise HTTPException(
                429, "Too many requests. Try again shortly.", headers={"Retry-After": str(retry)}
            )
        q.append(t)

    def reset(self) -> None:
        """Forget everything (tests)."""
        self._hits.clear()


def client_ip(request: Request) -> str:
    """The caller's address (the direct peer; proxies are not trusted by default)."""
    return request.client.host if request.client else "unknown"
