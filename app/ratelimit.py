"""Anti-spam helpers.

* reporter_hash(): salted SHA-256 of client IP + User-Agent. Raw IPs are never stored.
* SlidingWindowLimiter: N submissions per reporter per window (in-process).
  For several workers/instances, swap for Redis (INCR + EXPIRE) with the same API.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from .config import settings


def client_ip(request: Request) -> str:
    if settings.trust_proxy_headers:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def reporter_hash(request: Request) -> str:
    raw = f"{settings.ip_hash_salt}|{client_ip(request)}|{request.headers.get('user-agent', '')}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class SlidingWindowLimiter:
    MAX_KEYS = 10_000  # above this, forget reporters whose window has passed

    def __init__(self, max_hits: int, window_s: int):
        self.max_hits, self.window_s = max_hits, window_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, now: float | None = None) -> tuple[bool, int]:
        """Returns (allowed, retry_after_seconds)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) > self.MAX_KEYS:
                self._hits = defaultdict(deque, {k: v for k, v in self._hits.items()
                                                 if v and now - v[-1] <= self.window_s})
            q = self._hits[key]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.max_hits:
                return False, int(self.window_s - (now - q[0])) + 1
            q.append(now)
            return True, 0


limiter = SlidingWindowLimiter(settings.rate_limit_max, settings.rate_limit_window_s)
