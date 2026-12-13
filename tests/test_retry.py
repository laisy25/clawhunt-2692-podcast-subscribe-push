"""验收 3：模拟 5xx 时同一用户最多重试 3 次。

口径写清楚：**首次调用 + 最多 3 次重试 = 最多 4 次调用**；
``push_log.attempts`` 记总调用次数，因此上限是 ``1 + max_retries``。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.services.push import PushService
from tests.factories import create_episode, create_show, create_subscription
from tests.support import log_for, publish_and_drain


def service_with(settings, factory, client_stub, tokens, limiter, clock, **changes) -> PushService:
    patched = replace(settings, **changes)
    return PushService(
        factory, patched, client_stub, tokens, limiter=limiter, clock=clock, sleeper=clock
    )


def retry_sleeps(clock) -> list[float]:
    """限速的 0.001s 微睡眠与重试退避混在同一个假时钟里，按量级分开看。"""
    return [round(s, 6) for s in clock.sleeps if s >= 0.005]


def test_5xx_retries_three_times_then_fails(
    session, state_machine, listener, client_stub, clock
) -> None:
    """验收 3 主用例：持续 5xx，同一用户最多重试 3 次（共 4 次调用）。"""
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="flaky", scope="all", quota=3)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=10)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert len(client_stub.calls_for("openid-flaky")) == 4  # 1 次首发 + 3 次重试
    assert client_stub.attempts_by_openid["openid-flaky"] == 4
    assert summary.failed == 1
    assert summary.sent == 0

    row = log_for(session, episode.id, subscriber.user_id)
    assert row.status == "failed"
    assert row.attempts == 4
    assert row.error_code == "retry_exhausted"

    assert len(retry_sleeps(clock)) == 3, "3 次重试之间各退避一次"


def test_5xx_then_success_marks_sent(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 502, times=2)
    client_stub.succeed_next("openid-flaky")

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.sent == 1
    assert len(client_stub.calls_for("openid-flaky")) == 3
    row = log_for(session, episode.id, subscriber.user_id)
    assert row.status == "sent"
    assert row.attempts == 3
    assert row.msgid is not None


def test_backoff_delays_double(
    settings, factory, client_stub, tokens, limiter, clock, session, state_machine
) -> None:
    """指数退避：0.01 → 0.02 → 0.04（base=0.01、multiplier=2）。"""
    service = service_with(settings, factory, client_stub, tokens, limiter, clock)
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=3)
    client_stub.succeed_next("openid-flaky")

    state_machine.publish(episode.id)
    summary = service.trigger(episode.id)

    assert summary.sent == 1
    assert retry_sleeps(clock) == [0.01, 0.02, 0.04]


def test_backoff_is_capped_by_max_seconds(
    settings, factory, client_stub, tokens, limiter, clock, session, state_machine
) -> None:
    service = service_with(
        settings, factory, client_stub, tokens, limiter, clock, retry_max_seconds=0.015
    )
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=3)
    client_stub.succeed_next("openid-flaky")

    state_machine.publish(episode.id)
    service.trigger(episode.id)

    assert retry_sleeps(clock) == [0.01, 0.015, 0.015]


def test_max_retries_zero_means_single_attempt(
    settings, factory, client_stub, tokens, limiter, clock, session, state_machine
) -> None:
    service = service_with(settings, factory, client_stub, tokens, limiter, clock, max_retries=0)
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=5)

    state_machine.publish(episode.id)
    summary = service.trigger(episode.id)

    assert summary.failed == 1
    assert len(client_stub.calls) == 1
    assert retry_sleeps(clock) == []


def test_network_timeout_is_retried(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="timeout-user", scope="all", quota=2)
    client_stub.fail_next("openid-timeout-user", "timeout", times=2)
    client_stub.succeed_next("openid-timeout-user")

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.sent == 1
    row = log_for(session, episode.id, subscriber.user_id)
    assert row.attempts == 3


def test_token_fetch_failure_is_retried(
    session, state_machine, push_service, listener, client_stub, tokens
) -> None:
    """access_token 获取失败按可重试处理：恢复后仍然送达。"""
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    tokens._fail_times = 2  # noqa: SLF001 - 桩的故障注入开关

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.sent == 1
    assert tokens.fetch_failures == 2


def test_retry_limit_applies_per_user(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    for i in range(2):
        create_subscription(session, user=f"flaky-{i}", scope="all", quota=2)
        client_stub.fail_next(f"openid-flaky-{i}", "retryable", 503, times=10)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.failed == 2
    assert len(client_stub.calls) == 8  # 每人 4 次
    assert all(n == 4 for n in client_stub.attempts_by_openid.values())


def test_unpublish_during_retry_cancels(
    session, state_machine, listener, client_stub
) -> None:
    """重试等待期间节目被下架：不再重试，记 cancelled，批次仍闭合。"""
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    client_stub.fail_next("openid-member-1", "retryable", 500, times=10)

    def hook(call, attempt):  # noqa: ANN001
        if attempt == 1:
            state_machine.unpublish(episode.id, reason="紧急下架")

    client_stub.on_send = hook

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert len(client_stub.calls) == 1  # 没有第 2 次调用
    assert summary.cancelled == 1
    assert summary.failed == 0
    assert summary.accounted == summary.total

    from tests.support import logs

    row = logs(session, episode.id)[0]
    assert row.status == "cancelled"
    assert row.error_code == "episode_unpublished"
    assert row.attempts == 1


@pytest.mark.parametrize("status", [500, 502, 503])
def test_various_5xx_are_retryable(
    session, state_machine, listener, client_stub, status: int
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="flaky", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", status, times=1)
    client_stub.succeed_next("openid-flaky")
    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.sent == 1
    assert len(client_stub.calls) == 2
