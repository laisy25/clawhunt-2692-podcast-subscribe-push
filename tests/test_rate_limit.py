"""令牌桶限速：用假时钟验证放行时刻，不靠真等。"""

from __future__ import annotations

import pytest

from app.clock import FakeClock
from app.services.rate_limit import TokenBucket


def bucket(rate: float, capacity: float = 1.0, clock: FakeClock | None = None) -> tuple[TokenBucket, FakeClock]:
    clk = clock or FakeClock()
    return TokenBucket(rate, capacity=capacity, clock=clk, sleeper=clk), clk


def test_first_token_is_immediate() -> None:
    limiter, _ = bucket(20)
    assert limiter.acquire() == 0.0


def test_second_token_waits_one_interval() -> None:
    limiter, clock = bucket(20)
    start = clock.monotonic()
    limiter.acquire()
    limiter.acquire()
    assert clock.monotonic() - start == pytest.approx(0.05, abs=1e-9)


def test_ten_acquisitions_pace_to_20_per_second() -> None:
    limiter, clock = bucket(20)
    start = clock.monotonic()
    for _ in range(10):
        limiter.acquire()
    # 10 条消息产生 9 个间隔（首条立即放行），共 0.45 秒
    assert clock.monotonic() - start == pytest.approx(0.45, abs=1e-6)
    assert limiter.waited_total == pytest.approx(0.45, abs=1e-6)


def test_capacity_allows_initial_burst() -> None:
    limiter, clock = bucket(10, capacity=5)
    start = clock.monotonic()
    for _ in range(5):
        limiter.acquire()
    assert clock.monotonic() == start  # 桶里有 5 个令牌，瞬时放行
    limiter.acquire()
    assert clock.monotonic() - start == pytest.approx(0.1, abs=1e-9)


def test_wait_time_matches_remaining_deficit() -> None:
    limiter, clock = bucket(4, capacity=2)
    start = clock.monotonic()
    for _ in range(4):
        limiter.acquire()
    # 2 个突发 + 2 个各等 0.25s
    assert clock.monotonic() - start == pytest.approx(0.5, abs=1e-6)


def test_try_acquire_is_non_blocking() -> None:
    limiter, clock = bucket(1, capacity=1)
    assert limiter.try_acquire() is True
    start = clock.monotonic()
    assert limiter.try_acquire() is False
    assert clock.monotonic() == start  # 没有等待
    clock.advance(1.0)
    assert limiter.try_acquire() is True


def test_acquired_counter() -> None:
    limiter, _ = bucket(100)
    for _ in range(7):
        limiter.acquire()
    assert limiter.acquired == 7


def test_invalid_rate_rejected() -> None:
    with pytest.raises(ValueError):
        TokenBucket(0)


def test_invalid_capacity_rejected() -> None:
    with pytest.raises(ValueError):
        TokenBucket(10, capacity=0.5)


def test_tokens_do_not_accumulate_beyond_capacity() -> None:
    limiter, clock = bucket(10, capacity=1)
    clock.advance(100)  # 闲置很久
    limiter.acquire()
    start = clock.monotonic()
    limiter.acquire()
    # 容量 1：闲置多久都只攒 1 个令牌，第二条仍需等一个间隔
    assert clock.monotonic() - start == pytest.approx(0.1, abs=1e-9)


def test_acquire_terminates_under_float_error() -> None:
    """回归：时钟量级很大、间隔又不能被浮点精确表示时，acquire 不能原地打转。"""
    clock = FakeClock(current=1_000_000.0)
    limiter = TokenBucket(7.3, capacity=1, clock=clock, sleeper=clock)
    for _ in range(20):
        limiter.acquire()
    # 19 个间隔 × (1/7.3) 秒
    assert clock.monotonic() - 1_000_000.0 == pytest.approx(19 / 7.3, abs=1e-6)


def test_acquire_snaps_when_sleeper_undersleeps() -> None:
    """休眠器少睡一点点也不能死循环：等过一次后补齐令牌。"""

    class StingyClock(FakeClock):
        def sleep(self, seconds: float) -> None:
            self.sleeps.append(seconds)
            self.advance(seconds * 0.999)  # 故意少睡 0.1%

    clock = StingyClock()
    limiter = TokenBucket(20, capacity=1, clock=clock, sleeper=clock)
    limiter.acquire()
    waited = limiter.acquire()
    assert waited == pytest.approx(0.05)
    assert clock.monotonic() > 1_000_000.0
