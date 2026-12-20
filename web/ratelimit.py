"""In-memory sliding-window rate limiter, per client IP.

Good for a single server instance. With several instances behind a load balancer,
move this to a shared store such as Redis.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Deque, Dict, Optional


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 3600.0):
        self.limit = limit
        self.window = window_seconds
        self._hits: Dict[str, Deque[float]] = {}
        self._last_sweep: Optional[float] = None

    def check(self, key: str, now: Optional[float] = None) -> Optional[int]:
        """Record a hit. Returns None if allowed, else seconds until the next slot frees."""
        if self.limit <= 0:
            return None
        now = time.monotonic() if now is None else now
        self._sweep(now)
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, int(self.window - (now - hits[0])) + 1)
        hits.append(now)
        return None

    def _sweep(self, now: float) -> None:
        """Drop idle clients now and then so memory doesn't grow without bound."""
        if self._last_sweep is None:
            self._last_sweep = now
            return
        if now - self._last_sweep < self.window:
            return
        self._last_sweep = now
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= self.window]:
            del self._hits[key]
