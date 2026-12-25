"""Thread-safe and asyncio-compatible service-level 429 rate-limit coordinator."""
from __future__ import annotations

import asyncio
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import random
import threading
import time

RETRYABLE_STATUSES = frozenset((429, 502, 503, 504, 529))
SERVER_ERROR_BACKOFFS = (0.8, 2.0)
DEFAULT_429_BACKOFFS = (1.5, 3.0, 6.0, 12.0)
SINGLE_COOLDOWN_CAP_S = 45.0
HARD_FAIL_RETRY_AFTER_S = 120.0
JOB_COOLDOWN_BUDGET_S = 180.0
WAKEUP_STAGGER_S = 0.25


def parse_retry_after(headers, *, now_wall: float | None = None) -> float | None:
    """Parse numeric seconds, retry-after-ms, or RFC 9110 HTTP-date Retry-After."""
    if not headers:
        return None
    ms_raw = headers.get("retry-after-ms")
    if ms_raw is not None:
        try:
            ms = float(str(ms_raw).strip())
            if math.isfinite(ms) and ms >= 0:
                return ms / 1000.0
        except ValueError:
            pass
    raw = headers.get("Retry-After")
    if raw is None or not str(raw).strip():
        return None
    value = str(raw).strip()
    try:
        seconds = float(value)
        if math.isfinite(seconds):
            return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        current = time.time() if now_wall is None else now_wall
        return max(0.0, dt.timestamp() - current)
    except (TypeError, ValueError, OverflowError):
        return None


class RateLimitCoordinator:
    """Coordinates shared 429 cooldown windows across concurrent requests in a job."""

    def __init__(
        self,
        *,
        single_cap_s: float = SINGLE_COOLDOWN_CAP_S,
        hard_fail_s: float = HARD_FAIL_RETRY_AFTER_S,
        total_budget_s: float = JOB_COOLDOWN_BUDGET_S,
        stagger_s: float = WAKEUP_STAGGER_S,
        clock=time.monotonic,
        wall_clock=time.time,
        rng: random.Random | None = None,
    ):
        self._lock = threading.Lock()
        self.single_cap_s = single_cap_s
        self.hard_fail_s = hard_fail_s
        self.total_budget_s = total_budget_s
        self.stagger_s = stagger_s
        self._clock = clock
        self._wall_clock = wall_clock
        self._rng = rng or random.Random()
        self._cooldown_until = 0.0
        self._next_release_at = 0.0
        self._wall_cooldown_spent_s = 0.0
        self._lead_delay = 0.0
        self._lead_recorded_at = -1.0
        self._exhausted = False
        self._pause_reason: str | None = None
        self._retry_after_s: float | None = None

    @property
    def spent_budget_s(self) -> float:
        with self._lock:
            return self._wall_cooldown_spent_s

    @property
    def cooldown_until(self) -> float:
        with self._lock:
            return self._cooldown_until

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return self._exhausted

    @property
    def pause_reason(self) -> str | None:
        with self._lock:
            return self._pause_reason

    @property
    def retry_after_s(self) -> float | None:
        with self._lock:
            return self._retry_after_s

    def jittered_backoff(self, base_delay: float) -> float:
        factor = self._rng.uniform(0.85, 1.15)
        return max(0.1, base_delay * factor)

    def reserve_slot(self) -> tuple[float, float]:
        """Called before each HTTP attempt; returns (delay_s, scheduled_until)."""
        with self._lock:
            now = self._clock()
            if now >= self._cooldown_until and now >= self._next_release_at:
                return 0.0, now
            if self._next_release_at <= self._cooldown_until:
                # Single lead probe wakes right when the cooldown window expires.
                scheduled = max(now, self._cooldown_until)
                self._next_release_at = scheduled + self.stagger_s
                if self._lead_recorded_at >= 0 and 0.0 <= (now - self._lead_recorded_at) < 0.05:
                    return self._lead_delay, scheduled
                return max(0.0, scheduled - now), scheduled
            base_target = max(now, self._cooldown_until, self._next_release_at)
            remaining = max(0.5, self._cooldown_until - now)
            jitter = self._rng.uniform(0.05, 0.25) * min(4.0, remaining)
            scheduled = base_target + jitter
            self._next_release_at = scheduled + self.stagger_s
            return max(0.0, scheduled - now), scheduled

    def reserve_send_delay(self) -> float:
        return self.reserve_slot()[0]

    def record_429(self, headers, attempt: int) -> bool:
        """Advance shared cooldown_until on 429. Latches exhausted and returns False
        when budget is exhausted or Retry-After exceeds hard_fail_s."""
        parsed = parse_retry_after(headers, now_wall=self._wall_clock())
        with self._lock:
            if self._exhausted:
                return False
            if parsed is not None and parsed > self.hard_fail_s:
                self._exhausted = True
                self._pause_reason = "rate_limit_retry_after"
                self._retry_after_s = round(parsed, 1)
                return False
            if parsed is not None and parsed > 0:
                delay = min(self.hard_fail_s, max(0.5, parsed))
            else:
                idx = min(max(0, attempt), len(DEFAULT_429_BACKOFFS) - 1)
                delay = min(self.single_cap_s, DEFAULT_429_BACKOFFS[idx])
            now = self._clock()
            candidate_until = now + delay
            effective_start = max(now, self._cooldown_until)
            extension = max(0.0, candidate_until - effective_start)
            if self._wall_cooldown_spent_s + extension > self.total_budget_s:
                self._exhausted = True
                self._pause_reason = "rate_limit_budget_exhausted"
                self._retry_after_s = round(parsed, 1) if parsed is not None and parsed > 0 else round(delay, 1)
                return False
            self._wall_cooldown_spent_s += extension
            if candidate_until > self._cooldown_until:
                self._cooldown_until = candidate_until
                self._lead_delay = delay
                self._lead_recorded_at = now
            if self._next_release_at < self._cooldown_until:
                self._next_release_at = self._cooldown_until
            return True

    async def wait_turn_async(self) -> float:
        last_scheduled = 0.0
        while True:
            delay, scheduled = self.reserve_slot()
            last_scheduled = max(last_scheduled, scheduled)
            if delay <= 0:
                return last_scheduled
            await asyncio.sleep(delay)
            if self.cooldown_until <= scheduled:
                return last_scheduled

    def wait_turn_sync(self) -> float:
        last_scheduled = 0.0
        while True:
            delay, scheduled = self.reserve_slot()
            last_scheduled = max(last_scheduled, scheduled)
            if delay <= 0:
                return last_scheduled
            time.sleep(delay)
            if self.cooldown_until <= scheduled:
                return last_scheduled
