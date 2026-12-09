"""HTTP resilience helpers: sliding-window rate limiting and structured Cloud Logging."""

from __future__ import annotations

import json
import logging
import math
import time
from collections import defaultdict, deque
from collections.abc import Callable
from threading import Lock

_HTTP_LOGGER = logging.getLogger("gemini_kedb.http")


class SlidingWindowRateLimiter:
    """Thread-safe per-client sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int = 60,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._lock = Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) for the given client key."""
        if self.max_requests <= 0:
            return True, 0

        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                wait_seconds = max(1, math.ceil(bucket[0] + self.window_seconds - now))
                return False, wait_seconds
            bucket.append(now)
            return True, 0


def emit_request_log(
    *,
    request_id: str,
    method: str,
    path: str,
    status_code: int,
    latency_ms: float,
    client_ip: str,
) -> None:
    """Emit a single-line JSON log compatible with Google Cloud Logging."""
    severity = "ERROR" if status_code >= 500 else ("WARNING" if status_code >= 400 else "INFO")
    payload = {
        "severity": severity,
        "request_id": request_id,
        "method": method,
        "path": path,
        "status": status_code,
        "latency_ms": round(latency_ms, 2),
        "client_ip": client_ip,
    }
    _HTTP_LOGGER.info(json.dumps(payload, separators=(",", ":")))
