"""验收 1 与验收 4：重复发布不重推、推送中途下架计数闭合。

验收 1：同一节目触发两次发布，每位订阅者只收到 1 条。
验收 4：推送中途下架后 sent + failed + skipped + cancelled 等于 total。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.errors import ConflictError, NotFoundError
from app.models import PushBatch
from tests.factories import create_episode, create_show, create_subscription, quota_of
from tests.support import batches, log_for, logs, publish_and_drain, statuses


def test_second_publish_does_not_resend(session, state_machine, listener, client_stub) -> None:
    """验收 1 主用例：同一节目发布两次（下架后再次上线），每位订阅者只收到 1 条。"""
    show = create_show(session)
    episode = create_episode(session, show)
    subscribers = [
        create_subscription(session, user=f"member-{i}", scope="all", quota=3) for i in range(3)
    ]

    first = publish_and_drain(state_machine, listener, episode.id)[0]
    assert (first.total, first.sent, first.skipped) == (3, 3, 0)

    state_machine.unpublish(episode.id, reason="内容返工后重新上线")
    second = publish_and_drain(state_machine, listener, episode.id)[0]
    assert (second.total, second.sent, second.skipped) == (3, 0, 3)

    # 每位订阅者的 openid 只被调用一次
    assert len(client_stub.calls) == 3
    for subscriber in subscribers:
        assert len(client_stub.calls_for(subscriber.openid)) == 1
        assert quota_of(session, subscriber) == 2

    rows = logs(session, episode.id)
    assert len(rows) == 3
    assert all(row.status == "sent" for row in rows)
    assert statuses(session, episode.id) == {"sent": 3}
    assert len(batches(session, episode.id)) == 2


def test_duplicate_trigger_does_not_resend(session, state_machine, listener, client_stub,
                                          push_service) -> None:
    """事件被重复投递（或运维手动重跑）时，第二次触发只产生 skipped 批次。"""
    show = create_show(session)
    episode = create_episode(session, show)
    for i in range(2):
        create_subscription(session, user=f"member-{i}", scope="all", quota=3)

    state_machine.publish(episode.id)
    first = push_service.trigger(episode.id)
    second = push_service.trigger(episode.id)

    assert first.sent == 2
    assert (second.total, second.sent, second.skipped) == (2, 0, 2)
    assert len(client_stub.calls) == 2


def test_second_batch_marks_existing_pushes_as_skipped(
    session, state_machine, listener, push_service
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=3)

    publish_and_drain(state_machine, listener, episode.id)
    second = push_service.trigger(episode.id)
    stored = session.get(PushBatch, second.batch_id)
    assert stored is not None
    assert stored.skipped == 1
    assert stored.sent == 0
    assert stored.sent + stored.failed + stored.skipped + stored.cancelled == stored.total


def test_republish_after_unpublish_does_not_resend(
    session, state_machine, listener, client_stub
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=3)
    create_subscription(session, user="member-2", scope="all", quota=3)

    publish_and_drain(state_machine, listener, episode.id)
    assert len(client_stub.calls) == 2

    state_machine.unpublish(episode.id, reason="内容返工")
    second = publish_and_drain(state_machine, listener, episode.id)[0]

    assert second.sent == 0
    assert second.skipped == 2
    assert len(client_stub.calls) == 2  # 没有新增调用


def test_unpublish_mid_push_cancels_remaining(
    session, state_machine, listener, client_stub
) -> None:
    """验收 4：推送到第 3 条时下架，剩余全部 cancelled，四类计数之和等于 total。"""
    show = create_show(session)
    episode = create_episode(session, show)
    for i in range(6):
        create_subscription(session, user=f"member-{i}", scope="all", quota=2)

    fired = {"done": False}

    def hook(call, attempt):  # noqa: ANN001 - 桩回调签名
        if len(client_stub.calls) == 3 and not fired["done"]:
            state_machine.unpublish(episode.id, reason="临时下架整改")
            fired["done"] = True

    client_stub.on_send = hook

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert fired["done"] is True
    assert summary.total == 6
    assert summary.sent == 3
    assert summary.cancelled == 3
    assert summary.accounted == summary.total
    assert summary.status == "cancelled"
    assert len(client_stub.calls) == 3

    counts = statuses(session, episode.id)
    assert counts == {"sent": 3, "cancelled": 3}
    cancelled = [row for row in logs(session, episode.id) if row.status == "cancelled"]
    assert all(row.error_code == "episode_unpublished" for row in cancelled)
    assert all(row.attempts == 0 for row in cancelled)


def test_mixed_outcomes_close_the_batch(session, state_machine, listener, client_stub) -> None:
    """四类计数闭合：成功 / 额度为 0 / 5xx 用尽 / 用户拒收 混在一起。"""
    show = create_show(session)
    episode = create_episode(session, show)

    create_subscription(session, user="ok-1", scope="all", quota=2)
    create_subscription(session, user="ok-2", scope="all", quota=2)
    create_subscription(session, user="no-quota", scope="all", quota=0)
    create_subscription(session, user="flaky", scope="all", quota=2)
    create_subscription(session, user="refuser", scope="all", quota=2)
    client_stub.fail_next("openid-flaky", "retryable", 500, times=10)
    client_stub.fail_next("openid-refuser", "rejected", 43101)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.total == 5
    assert summary.sent == 2
    assert summary.failed == 1
    assert summary.skipped == 2
    assert summary.cancelled == 0
    assert summary.accounted == summary.total
    assert summary.status == "partial"


def test_no_subscribers_creates_empty_batch(
    session, state_machine, listener, client_stub
) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.total == 0
    assert summary.accounted == 0
    assert summary.status == "completed"
    assert client_stub.calls == []


def test_soft_deleted_subscription_not_targeted(session, state_machine, listener, clock) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="active-1", scope="all", quota=2)
    gone = create_subscription(session, user="gone", scope="all", quota=2)
    gone.deleted_at = clock.now()
    session.commit()

    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.total == 1


def test_unsubscribed_status_not_targeted(session, state_machine, listener) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="active-1", scope="all", quota=2)
    create_subscription(session, user="left", scope="all", quota=2, status="unsubscribed")
    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.total == 1


def test_other_org_subscription_not_targeted(session, state_machine, listener) -> None:
    from tests.factories import OTHER_ORG_ID

    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="same-org", scope="all", quota=2)
    create_subscription(session, user="other-org", scope="all", quota=2, org_id=OTHER_ORG_ID)
    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.total == 1


def test_show_scope_matches_only_that_show(session, state_machine, listener) -> None:
    show_a = create_show(session, slug="show-a", title="产业会客厅")
    show_b = create_show(session, slug="show-b", title="城市更新观察")
    episode = create_episode(session, show_a)
    create_subscription(session, user="fan-a", scope="show", show_id=show_a.id, quota=2)
    create_subscription(session, user="fan-b", scope="show", show_id=show_b.id, quota=2)
    create_subscription(session, user="fan-all", scope="all", quota=2)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]
    assert summary.total == 2
    assert summary.sent == 2


def test_user_with_both_scopes_targeted_once(session, state_machine, listener, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    show_sub = create_subscription(session, user="member-1", scope="show", show_id=show.id, quota=1)
    all_sub = create_subscription(session, user="member-1", scope="all", quota=5)

    summary = publish_and_drain(state_machine, listener, episode.id)[0]

    assert summary.total == 1
    assert summary.sent == 1
    assert len(client_stub.calls) == 1
    # show 级订阅更具体，额度从它扣
    assert quota_of(session, show_sub) == 0
    assert quota_of(session, all_sub) == 5


def test_trigger_unpublished_episode_conflicts(session, push_service) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    with pytest.raises(ConflictError) as excinfo:
        push_service.trigger(episode.id)
    assert excinfo.value.code == "episode_not_published"


def test_trigger_unknown_episode_raises_not_found(push_service) -> None:
    import uuid

    with pytest.raises(NotFoundError):
        push_service.trigger(uuid.uuid4())


def test_trigger_while_batch_running_conflicts(session, state_machine, push_service) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    session.add(
        PushBatch(
            org_id=episode.org_id,
            site_id=episode.site_id,
            episode_id=episode.id,
            total=0,
            status="running",
        )
    )
    session.commit()
    with pytest.raises(ConflictError) as excinfo:
        push_service.trigger(episode.id)
    assert excinfo.value.code == "push_already_running"


def test_drain_marks_event_dispatched(session, state_machine, listener) -> None:
    from app.models import DomainEvent

    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    publish_and_drain(state_machine, listener, episode.id)
    session.expire_all()
    event = session.execute(select(DomainEvent)).scalar_one()
    assert event.status == "dispatched"
    assert event.attempts == 1
    assert event.dispatched_at is not None
    assert listener.pending_count() == 0
    assert listener.drain(limit=5) == []


def test_log_records_page_path_and_msgid(session, state_machine, listener) -> None:
    show = create_show(session)
    episode = create_episode(session, show, slug="ep-042")
    subscriber = create_subscription(session, user="member-1", scope="all", quota=2)
    publish_and_drain(state_machine, listener, episode.id)
    row = log_for(session, episode.id, subscriber.user_id)
    assert row.status == "sent"
    assert row.page_path == "pages/podcast/episode?slug=ep-042&from=subscribe"
    assert row.msgid is not None and row.msgid.startswith("stub-msgid-")
    assert row.attempts == 1
