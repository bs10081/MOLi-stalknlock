"""Per-action rate limiting for the Hermes MCP server.

WHY THIS MATTERS: the backend's ``POST /admin/door/unlock`` has no throttling of
its own (verified finding #5). This limiter is the primary guard that stops a
misbehaving or hijacked agent from flooding the physical relay (hardware wear),
spamming Telegram, or hammering CRUD endpoints — without a human in the loop.

Each state-changing tool calls ``rate_limiter.is_allowed(action, limit)`` before
forwarding to the backend. Read-only tools are not limited.
"""
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional

WINDOW_SECONDS = 60.0


class RateLimiter:
    """Thread-safe, in-memory rate limiter keyed by action name.

    State is per-process and resets on restart. That's an accepted limitation
    here: the MCP server is a single long-running process and the backend audit
    trail (DoorEvent) is the durable record. (A persistent/Redis-backed limiter
    would be the upgrade if you ever run multiple MCP replicas.)
    """

    def __init__(self) -> None:
        # action -> timestamps (seconds) of recent allowed calls, oldest first
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def is_allowed(self, action: str, limit_per_minute: int, *, now: Optional[float] = None) -> bool:
        """Return True if a call for ``action`` is allowed right now, else False.

        Contract (the provided tests in tests/test_mcp_rate_limiter.py assert this):
          - Uses a 60-second sliding window (``WINDOW_SECONDS``).
          - Allow at most ``limit_per_minute`` calls whose timestamps fall within
            the last 60 seconds.
          - When allowed, RECORD this call's timestamp (so it counts against the
            window); when denied, do NOT record it.
          - Different ``action`` keys are independent.
          - ``limit_per_minute <= 0`` means "always deny".
          - Thread-safe: guard shared state with ``self._lock``.
          - ``now`` lets tests inject a clock; default to ``time.monotonic()``.

        A sliding window avoids the boundary burst allowed by a fixed-window
        counter, which matters when the protected action drives physical hardware.
        """
        if limit_per_minute <= 0:
            return False

        timestamp = time.monotonic() if now is None else now
        cutoff = timestamp - WINDOW_SECONDS

        with self._lock:
            hits = self._hits[action]
            # Drop timestamps that have aged out of the 60s window (oldest first).
            while hits and hits[0] <= cutoff:
                hits.popleft()

            if len(hits) >= limit_per_minute:
                return False  # denied — do NOT record, so it can't push the window

            hits.append(timestamp)
            return True


# Process-wide singleton used by the MCP tools.
rate_limiter = RateLimiter()
