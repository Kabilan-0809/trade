"""Client-side rate limiting and retry backoff (deterministic, injectable clock)."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

# Upstox "standard APIs": 50 per second, 500 per minute, 2,000 per 30 minutes.
UPSTOX_STANDARD_LIMITS = ((1.0, 50), (60.0, 500), (1800.0, 2000))


class RateLimiter:
    """Sliding windows; blocks (sleeps) until a request fits every window."""

    def __init__(self, limits=UPSTOX_STANDARD_LIMITS,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.limits = tuple(limits)
        self.clock = clock
        self.sleep = sleep
        self._events: deque[float] = deque()
        self._longest = max(w for w, _ in self.limits)

    def acquire(self) -> float:
        """Reserve one request slot. Returns the seconds waited."""
        waited = 0.0
        while True:
            now = self.clock()
            while self._events and self._events[0] <= now - self._longest:
                self._events.popleft()
            wait = 0.0
            for window, cap in self.limits:
                inside = [t for t in self._events if t > now - window]
                if len(inside) >= cap:
                    wait = max(wait, inside[-cap] + window - now)
            if wait <= 0:
                self._events.append(now)
                return waited
            self.sleep(wait)
            waited += wait


@dataclass(frozen=True)
class Backoff:
    """Exponential backoff: base, base*factor, ... capped; max_attempts total tries."""
    base: float = 0.5
    factor: float = 2.0
    cap: float = 30.0
    max_attempts: int = 4

    def delay(self, attempt: int) -> float:
        """Delay before retry number `attempt` (1-based)."""
        return min(self.cap, self.base * self.factor ** (attempt - 1))
