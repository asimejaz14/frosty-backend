"""Per-IP sliding-window limiter for sign-in attempts.

In-process: each worker counts on its own, so with N workers the effective
limit is up to N times the setting. Per-username lockout (in Postgres) is the
real guard; this one only blunts spraying from a single address.
"""

import time
from collections import deque

from fastapi import Request


class SlidingWindow:
    def __init__(self, limit: int, window_seconds: float, max_keys: int = 50_000):
        self.limit = limit
        self.window = window_seconds
        self.max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str) -> bool:
        """Record an attempt. False when the key is over the limit."""
        now = time.monotonic()
        q = self._hits.get(key)
        if q is None:
            if len(self._hits) >= self.max_keys:
                self._prune(now)
            q = self._hits[key] = deque()
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True

    def _prune(self, now: float) -> None:
        for k in [k for k, q in self._hits.items() if not q or now - q[-1] > self.window]:
            del self._hits[k]
        if len(self._hits) >= self.max_keys:
            self._hits.clear()


def client_ip(request: Request) -> str:
    # Run uvicorn with --proxy-headers --forwarded-allow-ips behind a proxy so
    # request.client reflects the real address.
    return request.client.host if request.client else "unknown"
