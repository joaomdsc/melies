"""Per-IP sliding-window rate limiter protecting Cloud Run & local API endpoints."""

from __future__ import annotations

import math
import time
from collections import deque


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter (requests per 60-second window)."""

    def __init__(self, *, max_requests_per_minute: int = 20, window_seconds: float = 60.0) -> None:
        self._limit = max(1, max_requests_per_minute)
        self._window = window_seconds
        self._buckets: dict[str, deque[float]] = {}

    def check(self, key: str) -> tuple[bool, int]:
        """Record a request for `key` if allowed, returning `(allowed, retry_after_seconds)`."""
        now = time.monotonic()
        cutoff = now - self._window
        bucket = self._buckets.setdefault(key, deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= self._limit:
            oldest = bucket[0]
            retry_after = max(1, math.ceil((oldest + self._window) - now))
            return False, retry_after

        bucket.append(now)
        return True, 0
