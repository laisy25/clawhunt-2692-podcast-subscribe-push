"""限速在真实推送路径上生效（全局限速每秒 20 条）。

两个层次：

* 假时钟：精确断言相邻两次发送的间隔与跨批次共享（不真等）；
* 真时钟：起一个真实 PushService（SystemClock/SystemSleeper），用墙钟证明真的被拖慢。
"""

from __future__ import annotations

import time
from dataclasses import replace

from app.clock import SystemClock, SystemSleeper
from app.services.push import PushService
from app.services.rate_limit import TokenBucket
from app.services.wechat import StubSubscribeMessageClient
from tests.factories import create_episode, create_show, create_subscription
from tests.support import publish_and_drain


def test_global_limiter_paces_sends(
    settings, factory, client_stub, tokens, limiter, clock, session, state_machine
) -> None:
    service = PushService(
        factory,
        replace(settings, rate_limit_per_second=20.0),
        client_stub,
        tokens,
        limiter=TokenBucket(20.0, capacity=1, clock=clock, sleeper=clock),
        clock=clock,
        sleeper=clock,
    )
    show = create_show(session)
    episode = create_episode(session, show)
    for i in range(6):
        create_subscription(session, user=f"member-{i}", scope="all", quota=2)

    state_machine.publish(episode.id)
    summary = service.trigger(episode.id)

    assert summary.sent == 6
    sends = sorted(call.at for call in client_stub.calls)
    gaps = [round(b - a, 6) for a, b in zip(sends, sends[1:], strict=False)]
    assert gaps == [0.05] * 5  # 每秒 20 条 = 每 50ms 一条
    assert round(sends[-1] - sends[0], 6) == 0.25


def test_limiter_shared_across_two_batches(
    settings, factory, client_stub, tokens, clock, session, state_machine
) -> None:
    service = PushService(
        factory,
        replace(settings, rate_limit_per_second=20.0),
        client_stub,
        tokens,
        limiter=TokenBucket(20.0, capacity=1, clock=clock, sleeper=clock),
        clock=clock,
        sleeper=clock,
    )
    show = create_show(session)
    first_episode = create_episode(session, show, slug="ep-001")
    second_episode = create_episode(session, show, slug="ep-002")
    for i in range(3):
        create_subscription(session, user=f"member-{i}", scope="all", quota=5)

    state_machine.publish(first_episode.id)
    service.trigger(first_episode.id)
    first_batch_calls = len(client_stub.calls)
    state_machine.publish(second_episode.id)
    service.trigger(second_episode.id)

    calls_after = client_stub.calls
    boundary_gap = calls_after[first_batch_calls].at - calls_after[first_batch_calls - 1].at
    # 两个批次之间没有"重置"，第 4 条消息仍然要等满一个间隔
    assert round(boundary_gap, 6) == 0.05


def test_wall_clock_pacing_is_real(
    settings, factory, tokens, session, state_machine
) -> None:
    """真时钟：5 条消息按 20/s 至少需要 4 个 50ms 间隔。"""
    clock = SystemClock()
    client = StubSubscribeMessageClient(clock=clock)
    limiter = TokenBucket(20.0, capacity=1, clock=clock, sleeper=SystemSleeper())
    service = PushService(
        factory,
        replace(settings, rate_limit_per_second=20.0),
        client,
        tokens,
        limiter=limiter,
        clock=clock,
        sleeper=SystemSleeper(),
    )
    show = create_show(session)
    episode = create_episode(session, show)
    for i in range(5):
        create_subscription(session, user=f"member-{i}", scope="all", quota=2)

    state_machine.publish(episode.id)
    started = time.monotonic()
    summary = service.trigger(episode.id)
    elapsed = time.monotonic() - started

    assert summary.sent == 5
    assert elapsed >= 0.19, f"实际耗时 {elapsed:.3f}s，限速没有生效"


def test_rate_limit_applies_to_retries_too(
    settings, factory, client_stub, tokens, clock, session, state_machine
) -> None:
    service = PushService(
        factory,
        replace(settings, rate_limit_per_second=20.0),
        client_stub,
        tokens,
        limiter=TokenBucket(20.0, capacity=1, clock=clock, sleeper=clock),
        clock=clock,
        sleeper=clock,
    )
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=2)

    state_machine.publish(episode.id)
    summary = service.trigger(episode.id)

    assert summary.sent == 1
    sends = sorted(call.at for call in client_stub.calls)
    gaps = [round(b - a, 6) for a, b in zip(sends, sends[1:], strict=False)]
    # 重试也要先过限速：退避 0.01/0.02 都短于 50ms 的令牌间隔，因此实际间隔仍是 0.05
    assert gaps == [0.05, 0.05]
