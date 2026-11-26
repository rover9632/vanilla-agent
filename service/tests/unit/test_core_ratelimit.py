"""Unit tests for app.core.ratelimit (docs/plan.md T3.3/T3.4, §8.11).

The limiter is a brake, not a guarantee: these tests pin the *semantics* an
operator will reason about — which calls consume, when the window frees up, how
long it says to wait, and that memory stays bounded under a flood of keys.
Everything runs on FakeClock (monotonic), so no test sleeps or measures.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core.clock import FakeClock, use_clock
from app.core.ratelimit import MAX_WINDOW_S, RateLimiter


@pytest.fixture(autouse=True)
def clock() -> Iterator[FakeClock]:
    fake = FakeClock()
    with use_clock(fake):
        yield fake


@pytest.fixture
def limiter() -> RateLimiter:
    return RateLimiter()


def take(
    limiter: RateLimiter,
    key: str = "1.2.3.4",
    *,
    capacity: int = 3,
    window: float = 100.0,
):
    return limiter.take("bucket", key, capacity=capacity, window_s=window)


# --- the basic window ---------------------------------------------------------


def test_allows_up_to_capacity_then_refuses(limiter: RateLimiter) -> None:
    decisions = [take(limiter) for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]
    assert decisions[2].retry_after_s is None
    assert decisions[3].retry_after_s is not None and decisions[3].retry_after_s > 0


def test_refusal_names_how_long_to_wait(clock: FakeClock, limiter: RateLimiter) -> None:
    assert take(limiter, capacity=1, window=100).allowed
    clock.advance(30)
    refused = take(limiter, capacity=1, window=100)
    assert refused.allowed is False
    assert refused.retry_after_s == pytest.approx(70, abs=0.01)


def test_window_frees_up_as_hits_expire(clock: FakeClock, limiter: RateLimiter) -> None:
    for _ in range(3):
        assert take(limiter, capacity=3, window=100).allowed
    assert take(limiter, capacity=3, window=100).allowed is False

    clock.advance(99)  # nothing has aged out yet
    assert take(limiter, capacity=3, window=100).allowed is False

    clock.advance(2)  # the first hit left the window
    assert take(limiter, capacity=3, window=100).allowed is True


def test_sliding_not_fixed_windows(clock: FakeClock, limiter: RateLimiter) -> None:
    """Capacity comes back gradually (as each hit ages out), which is what makes
    the limit a rate rather than a burst-then-free quota."""
    clock.advance(0)
    assert take(limiter, capacity=2, window=100).allowed
    clock.advance(50)
    assert take(limiter, capacity=2, window=100).allowed
    assert take(limiter, capacity=2, window=100).allowed is False

    clock.advance(51)  # first hit is 101s old: out of the window
    assert take(limiter, capacity=2, window=100).allowed is True
    assert take(limiter, capacity=2, window=100).allowed is False


# --- the three verbs ----------------------------------------------------------


def test_check_consumes_nothing(limiter: RateLimiter) -> None:
    for _ in range(10):
        assert limiter.check("b", "k", capacity=1, window_s=10).allowed
    assert limiter.take("b", "k", capacity=1, window_s=10).allowed
    assert limiter.take("b", "k", capacity=1, window_s=10).allowed is False


def test_record_consumes_even_past_capacity(limiter: RateLimiter) -> None:
    """A quota is spent when the thing happened, including when it happened on
    top of an over-full window (§8.11's daily allowance is not a rate limit)."""
    assert limiter.take("q", "k", capacity=2, window_s=100).allowed
    assert limiter.record("q", "k", capacity=2, window_s=100).allowed  # 2nd
    over = limiter.record("q", "k", capacity=2, window_s=100)
    assert over.allowed is False
    assert over.remaining == 0
    assert limiter.remaining("q", "k", capacity=2, window_s=100) == 0


def test_remaining_is_never_negative(limiter: RateLimiter) -> None:
    for _ in range(5):
        limiter.record("q", "k", capacity=2, window_s=100)
    assert limiter.remaining("q", "k", capacity=2, window_s=100) == 0


# --- isolation ----------------------------------------------------------------


def test_keys_and_buckets_are_independent(limiter: RateLimiter) -> None:
    assert limiter.take("a", "one", capacity=1, window_s=10).allowed
    assert limiter.take("a", "two", capacity=1, window_s=10).allowed  # other peer
    assert limiter.take("a", "one", capacity=1, window_s=10).allowed is False
    assert limiter.take("b", "one", capacity=1, window_s=10).allowed  # other bucket
    assert limiter.observed_keys() == 3


def test_capacity_changes_apply_without_restarting(limiter: RateLimiter) -> None:
    """The caller passes the rule every call, so a reload that raises the limit
    takes effect immediately (and lowering it clamps existing hits too)."""
    assert take(limiter, capacity=2).allowed
    assert take(limiter, capacity=2).allowed
    assert take(limiter, capacity=2).allowed is False
    assert take(limiter, capacity=3).allowed
    assert take(limiter, capacity=1).allowed is False  # stricter policy wins


# --- memory -------------------------------------------------------------------


def test_key_table_is_lru_capped() -> None:
    limiter = RateLimiter(max_keys=3)
    for i in range(6):
        limiter.take("b", f"key-{i}", capacity=1, window_s=100)
    assert limiter.observed_keys() == 3
    # The oldest keys were forgotten, so they read as fresh.
    assert limiter.remaining("b", "key-0", capacity=1, window_s=100) == 1
    # The newest are still held.
    assert limiter.remaining("b", "key-5", capacity=1, window_s=100) == 0


def test_touching_a_key_keeps_it_alive() -> None:
    limiter = RateLimiter(max_keys=2)
    limiter.take("b", "hot", capacity=5, window_s=100)
    limiter.take("b", "cold", capacity=5, window_s=100)
    limiter.take("b", "hot", capacity=5, window_s=100)  # hot is most recent
    limiter.take("b", "new", capacity=5, window_s=100)  # evicts the LRU (cold)
    assert limiter.remaining("b", "cold", capacity=5, window_s=100) == 5
    assert limiter.remaining("b", "hot", capacity=5, window_s=100) == 3


def test_expired_keys_do_not_hold_memory(
    clock: FakeClock, limiter: RateLimiter
) -> None:
    for i in range(50):
        limiter.take("b", f"k{i}", capacity=1, window_s=10)
    clock.advance(11)
    limiter.take("b", "fresh", capacity=1, window_s=10)
    assert limiter.remaining("b", "k0", capacity=1, window_s=10) == 1


# --- reset --------------------------------------------------------------------


def test_reset_clears_one_bucket_or_all(clock: FakeClock, limiter: RateLimiter) -> None:
    limiter.take("a", "k", capacity=1, window_s=10)
    limiter.take("b", "k", capacity=1, window_s=10)
    assert limiter.take("a", "k", capacity=1, window_s=10).allowed is False
    assert limiter.reset("a") == 1
    assert limiter.take("a", "k", capacity=1, window_s=10).allowed
    assert limiter.take("b", "k", capacity=1, window_s=10).allowed is False
    assert limiter.reset() == 2  # ("a","k") came back from the take above
    assert limiter.take("b", "k", capacity=1, window_s=10).allowed


# --- forget (one key, one bucket — the login "consecutive" reset) ------------


def test_forget_clears_one_key_not_the_whole_bucket(
    clock: FakeClock, limiter: RateLimiter
) -> None:
    """The login guardrail needs *consecutive*, not *recent*: success forgets
    the emailing address's count while leaving every other key's hits intact
    (a shared bucket for many accounts)."""
    limiter.take("login_email", "a@e.test", capacity=3, window_s=100)
    limiter.take("login_email", "a@e.test", capacity=3, window_s=100)
    limiter.take("login_email", "b@e.test", capacity=3, window_s=100)
    assert (
        limiter.check("login_email", "a@e.test", capacity=3, window_s=100).remaining
        == 1
    )

    assert limiter.forget("login_email", "a@e.test") is True
    # a@e.test starts over, b@e.test is untouched.
    assert (
        limiter.check("login_email", "a@e.test", capacity=3, window_s=100).remaining
        == 3
    )
    assert (
        limiter.check("login_email", "b@e.test", capacity=3, window_s=100).remaining
        == 2
    )


def test_forget_reports_whether_anything_was_there(limiter: RateLimiter) -> None:
    assert limiter.forget("login_email", "ghost@e.test") is False
    limiter.take("login_email", "x@e.test", capacity=3, window_s=100)
    assert limiter.forget("login_email", "x@e.test") is True
    assert limiter.forget("login_email", "x@e.test") is False  # already gone


def test_forget_requires_a_named_bucket_and_key(limiter: RateLimiter) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        limiter.forget("", "k")
    with pytest.raises(ValueError, match="non-empty"):
        limiter.forget("b", "")


# --- validation ---------------------------------------------------------------


def test_constructor_rejects_a_nonpositive_key_cap() -> None:
    with pytest.raises(ValueError, match="max_keys"):
        RateLimiter(max_keys=0)


@pytest.mark.parametrize(
    ("capacity", "window_s"),
    [
        (0, 10.0),
        (-1, 10.0),
        (3, 0.0),
        (3, -1.0),
        (3, MAX_WINDOW_S + 1),
    ],
)
def test_nonsense_rules_are_refused(capacity: int, window_s: float) -> None:
    limiter = RateLimiter()
    with pytest.raises(ValueError):
        limiter.take("b", "k", capacity=capacity, window_s=window_s)


@pytest.mark.parametrize(
    ("bucket", "key"),
    [("", "k"), ("b", ""), ("", "")],
    ids=["no-bucket", "no-key", "neither"],
)
def test_buckets_and_keys_must_be_named(bucket: str, key: str) -> None:
    limiter = RateLimiter()
    with pytest.raises(ValueError, match="non-empty"):
        limiter.check(bucket, key, capacity=1, window_s=10)
