"""In-process sliding-window rate limiting (docs/plan.md §8.11, T3.3/T3.4).

Why this exists at all: open registration plus a single global provider key
(§13-D2) means any internet visitor can spend the operator's money and host
memory. §8.11's four guardrails call this module guardrail (a) — per-IP limits
on *registering*, and (T3.4) on *logging in*, deliberately in **separate
buckets** so a burst of failed logins cannot starve legitimate registration
traffic (or vice versa).

Three properties that follow from the design, stated because they are what an
operator must not be misled about:

- **Best-effort, not durable.** State lives in this process, so a restart
  clears the counters and a multi-process deployment (uvicorn workers) would
  multiply the effective limit by the worker count. ADR-014 fixes the shape —
  one process, one event loop — so the in-process answer is the honest one;
  a durable ledger would need a table plus a writer on every refusal, which is
  a much larger price for "slow the bulk registrant down". §8.11's own wording
  is 减缓批量开号, not 阻止.
- **Time is monotonic**, from :mod:`app.core.clock`, so an NTP correction
  cannot either freeze a bucket forever or open it early.
- **Memory is bounded** twice: per key, only hits inside the window survive
  (pruned on touch), and across keys the table is LRU-capped. An attacker
  spraying source IPs therefore costs a fixed footprint; the cost is that the
  *oldest* idle key is forgotten, which can only ever loosen a limit slightly
  for a key that was not being used anyway.

Not here: the refusal *semantics* (which endpoint answers 429 with what body —
that is the caller's, via :class:`app.core.errors.RateLimitedError`), and any
persistence, distributed counting, or trust of `X-Forwarded-For` (a
client-controlled header makes these limits bypassable by construction; the
deployment unwraps the proxy in front of uvicorn instead — §11, T13.6).
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Final

from app.core import clock as clock_mod

#: Keys above this are LRU-evicted. 4096 source addresses x a short deque each
#: is well under a megabyte, and no real deployment has that many *concurrent*
#: authenticated peers.
DEFAULT_MAX_KEYS: Final = 4096

#: A window longer than this is a policy smell (it is a quota, not a rate, and
#: quotas belong to `users.daily_token_budget` / §8.10 instead).
MAX_WINDOW_S: Final = 7 * 86400.0


@dataclass(frozen=True)
class RateDecision:
    """The outcome of one limiter call.

    ``retry_after_s`` is None when allowed (there is nothing to wait for) and
    always finite — the value is derived from a hit timestamp that is by
    construction inside the window.
    """

    allowed: bool
    remaining: int
    retry_after_s: float | None


class RateLimiter:
    """Named sliding windows, keyed by caller-chosen strings.

    Usage (§8.11's registration pair):

        limiter.take("register_attempt", ip, capacity=5, window_s=3600)   # per attempt
        limiter.check("register_day", ip, capacity=10, window_s=86400)    # before creating
        limiter.record("register_day", ip, capacity=10, window_s=86400)   # only on success

    The three verbs differ by side effect on purpose: an *attempt* always
    costs (that is what makes a guess storm slow), while a *quota* is spent
    only when the thing actually happened — §8.11's "超限 429 且不落库"
    requires that refused attempts do not eat the daily allowance.

    Not thread-safe and does not need to be: every caller is on the one event
    loop (ADR-014), and the methods contain no awaits.
    """

    def __init__(self, *, max_keys: int = DEFAULT_MAX_KEYS) -> None:
        if max_keys < 1:
            raise ValueError(f"max_keys must be >= 1 (got {max_keys})")
        self._max_keys = max_keys
        self._hits: dict[tuple[str, str], deque[float]] = {}
        # Touch order for LRU eviction of whole keys (not of individual hits).
        self._order: OrderedDict[tuple[str, str], None] = OrderedDict()

    def take(
        self, bucket: str, key: str, *, capacity: int, window_s: float
    ) -> RateDecision:
        """Consume one unit if the window still allows it."""
        return self._apply(
            bucket, key, capacity=capacity, window_s=window_s, mode="take"
        )

    def check(
        self, bucket: str, key: str, *, capacity: int, window_s: float
    ) -> RateDecision:
        """Would :meth:`take` or :meth:`record` succeed right now? No side effect."""
        return self._apply(
            bucket, key, capacity=capacity, window_s=window_s, mode="check"
        )

    def record(
        self, bucket: str, key: str, *, capacity: int, window_s: float
    ) -> RateDecision:
        """Consume one unit regardless of the window (a quota spent on success).

        The decision it returns describes the window *before* the consume, so a
        caller can log "this one went over" without re-deriving it.
        """
        return self._apply(
            bucket, key, capacity=capacity, window_s=window_s, mode="record"
        )

    def remaining(
        self, bucket: str, key: str, *, capacity: int, window_s: float
    ) -> int:
        """Units left in the window (never negative)."""
        return self.check(bucket, key, capacity=capacity, window_s=window_s).remaining

    def forget(self, bucket: str, key: str) -> bool:
        """Drop one key's hits inside a bucket. Returns whether anything was there.

        This is what makes the login guardrail read as *consecutive* failures
        rather than *recent* ones (§8.1): a successful login calls
        ``forget("login_email", email)`` so the next wrong password starts the
        count from zero, instead of inheriting last week's misses inside a long
        window. The IP bucket deliberately has no such call — a single successful
        login from a busy NAT must not launder an in-progress spray back to zero
        (see :mod:`app.auth.sessions`).
        """
        if not bucket or not key:
            raise ValueError("bucket and key must be non-empty")
        ident = (bucket, key)
        existed = self._hits.pop(ident, None) is not None
        self._order.pop(ident, None)
        return existed

    def reset(self, bucket: str | None = None) -> int:
        """Drop state (all buckets, or one). Returns how many keys were freed.

        Called by tests, and by the T5.2 reload path: after a config change the
        configured capacities are different numbers, and carrying old hits over
        a policy edit makes the new limit untestable ("I raised it to 500 and
        it still says 429").
        """
        if bucket is None:
            freed = len(self._order)
            self._hits.clear()
            self._order.clear()
            return freed
        doomed = [k for k in self._order if k[0] == bucket]
        for key in doomed:
            self._hits.pop(key, None)
            self._order.pop(key, None)
        return len(doomed)

    def observed_keys(self) -> int:
        """How many (bucket, key) pairs currently hold hits (a memory gauge)."""
        return len(self._order)

    # --- internals -------------------------------------------------------------

    def _apply(
        self,
        bucket: str,
        key: str,
        *,
        capacity: int,
        window_s: float,
        mode: str,
    ) -> RateDecision:
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1 (got {capacity})")
        if not 0 < window_s <= MAX_WINDOW_S:
            raise ValueError(
                f"window_s must be in (0, {MAX_WINDOW_S}] (got {window_s})"
            )
        if not bucket or not key:
            raise ValueError("bucket and key must be non-empty")

        now = clock_mod.monotonic()
        ident = (bucket, key)
        hits = self._hits.get(ident)
        if hits is not None:
            prune_window(now, window_s, hits)
            self._order.move_to_end(ident)
        used = 0 if hits is None else len(hits)
        allowed = used < capacity
        # The oldest live hit decides the wait: it is the one whose exit makes
        # room. Clamped at zero because a float subtraction can land a hair
        # below, and a *negative* Retry-After reads as "retry immediately" —
        # exactly the retry-storm signal the header exists to prevent.
        retry_after = (
            None if allowed or not hits else max(0.0, window_s - (now - hits[0]))
        )

        if mode == "check":
            return RateDecision(
                allowed=allowed,
                remaining=max(0, capacity - used),
                retry_after_s=retry_after,
            )
        if mode == "take" and not allowed:
            # Refused attempts consume nothing: the window is what it is, and a
            # caller that retried after `retry_after_s` would find room.
            return RateDecision(allowed=False, remaining=0, retry_after_s=retry_after)

        if hits is None:
            hits = deque()
            self._hits[ident] = hits
            self._order[ident] = None
        hits.append(now)  # `record` lands here even when over capacity (§8.11:
        self._order.move_to_end(ident)  # a quota is spent when it happened)
        while len(self._order) > self._max_keys:
            stale, _ = self._order.popitem(last=False)
            self._hits.pop(stale, None)
        return RateDecision(
            allowed=allowed,
            remaining=max(0, capacity - len(hits)),
            retry_after_s=retry_after,
        )


def prune_window(now: float, window_s: float, hits: deque[float]) -> None:
    """Drop hits that fell out of the window (in place, oldest first)."""
    cutoff = now - window_s
    while hits and hits[0] <= cutoff:
        hits.popleft()
