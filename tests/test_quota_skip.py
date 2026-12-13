"""验收 2：额度为 0 的用户计入 skipped，且不调用发送接口。

同时覆盖额度的三种结局：成功扣 1、用户拒收置 0、其他失败不动额度。
"""

from __future__ import annotations

from tests.factories import create_episode, create_show, create_subscription, quota_of
from tests.support import log_for, logs, publish_and_drain


def test_zero_quota_user_is_skipped_without_api_call(
    session, state_machine, listener, client_stub
) -> None:
    """验收 2 主用例：额度 0 → skipped，且发送接口一次都没被调用。"""
    show = create_show(session)
    episode = create_episode(session, show)
    exhausted = create_subscription(session, user="exhausted", scope="all", quota=0)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.total == 1
    assert summary.skipped == 1
    assert summary.sent == 0
    assert summary.accounted == summary.total
    assert client_stub.calls == []
    row = log_for(session, episode.id, exhausted.user_id)
    assert row.status == "skipped"
    assert row.error_code == "quota_exhausted"
    assert row.attempts == 0
    assert row.msgid is None


def test_zero_quota_user_still_counted_in_total(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="has-quota", scope="all", quota=2)
    create_subscription(session, user="no-quota", scope="all", quota=0)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.total == 2
    assert summary.sent == 1
    assert summary.skipped == 1
    assert len(client_stub.calls) == 1
    assert client_stub.calls_for("openid-no-quota") == []


def test_quota_exhausted_on_second_episode_is_skipped(
    session, state_machine, listener, client_stub
) -> None:
    """额度 1 的用户在第二期上线时额度已用尽，第二期记 skipped。"""
    show = create_show(session)
    first_episode = create_episode(session, show, slug="ep-001")
    second_episode = create_episode(session, show, slug="ep-002")
    subscriber = create_subscription(session, user="member-1", scope="all", quota=1)

    first = publish_and_drain(state_machine, listener, first_episode.id)[0]
    assert first.sent == 1
    assert quota_of(session, subscriber) == 0

    second = publish_and_drain(state_machine, listener, second_episode.id)[0]
    assert second.skipped == 1
    assert second.sent == 0
    assert len(client_stub.calls) == 1  # 第二期没有调用发送接口


def test_success_decrements_quota_by_one(session, state_machine, listener) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="member-1", scope="all", quota=3)
    publish_and_drain(state_machine, listener, episode.id)
    assert quota_of(session, subscriber) == 2


def test_quota_not_decremented_twice_for_same_episode(
    session, state_machine, listener, push_service
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="member-1", scope="all", quota=3)
    publish_and_drain(state_machine, listener, episode.id)
    # 事件重复投递 / 运维重跑：第二次触发不会再扣额度
    push_service.trigger(episode.id)
    assert quota_of(session, subscriber) == 2


def test_user_rejected_zeroes_quota_and_marks_skipped(
    session, state_machine, listener, client_stub
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="refuser", scope="all", quota=3)
    client_stub.fail_next("openid-refuser", "rejected", 43101)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.skipped == 1
    assert summary.failed == 0
    assert len(client_stub.calls) == 1  # 拒收不重试
    row = log_for(session, episode.id, subscriber.user_id)
    assert row.status == "skipped"
    assert row.error_code == "user_rejected"
    assert row.errcode == 43101
    assert quota_of(session, subscriber) == 0


def test_errcode_43104_also_counts_as_rejection(
    session, state_machine, listener, client_stub
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="never-subscribed", scope="all", quota=2)
    client_stub.fail_next("openid-never-subscribed", "rejected", 43104)
    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.skipped == 1
    assert quota_of(session, subscriber) == 0


def test_other_4xx_marks_failed_without_retry(
    session, state_machine, listener, client_stub
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="bad-template", scope="all", quota=3)
    client_stub.fail_next("openid-bad-template", "permanent", 40037)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.failed == 1
    assert len(client_stub.calls) == 1  # 其他 4xx 不重试
    row = log_for(session, episode.id, subscriber.user_id)
    assert row.status == "failed"
    assert row.error_code == "wechat_4xx"
    assert row.errcode == 40037
    assert row.attempts == 1
    assert quota_of(session, subscriber) == 3  # 失败不动额度


def test_retry_exhausted_keeps_quota(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscriber = create_subscription(session, user="flaky", scope="all", quota=3)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=10)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.failed == 1
    assert quota_of(session, subscriber) == 3


def test_skipped_and_sent_rows_coexist(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    create_subscription(session, user="member-2", scope="all", quota=0)
    publish_and_drain(state_machine, listener, episode.id)
    rows = {row.openid: row for row in logs(session, episode.id)}
    assert rows["openid-member-1"].status == "sent"
    assert rows["openid-member-2"].status == "skipped"
    assert rows["openid-member-2"].error_code == "quota_exhausted"
