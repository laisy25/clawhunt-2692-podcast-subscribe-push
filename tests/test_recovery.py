"""中断恢复：worker 崩溃留下的 pending 明细要能收口，批次不能永远停在 running。"""

from __future__ import annotations

from datetime import timedelta

from app.models import PushBatch, PushLog
from tests.factories import create_episode, create_show, create_subscription


def make_pending_log(session, episode, subscription, batch, *, created_at, status="pending"):
    log = PushLog(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        user_id=subscription.user_id,
        openid=subscription.openid,
        batch_id=batch.id,
        status=status,
        attempts=1,
        created_at=created_at,
    )
    session.add(log)
    session.commit()
    return log


def test_stale_pending_is_closed_as_failed(session, clock, push_service) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscription = create_subscription(session, user="member-1", scope="all", quota=2)
    batch = PushBatch(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        total=1,
        status="running",
    )
    session.add(batch)
    session.commit()
    log = make_pending_log(
        session, episode, subscription, batch, created_at=clock.now() - timedelta(hours=1)
    )

    recovered = push_service.recover_stale_pending(older_than_minutes=15)

    assert recovered == 1
    session.expire_all()
    refreshed_log = session.get(PushLog, log.id)
    assert refreshed_log.status == "failed"
    assert refreshed_log.error_code == "stale_pending"
    refreshed_batch = session.get(PushBatch, batch.id)
    assert refreshed_batch.failed == 1
    assert refreshed_batch.sent + refreshed_batch.failed == refreshed_batch.total
    assert refreshed_batch.status == "partial"


def test_fresh_pending_is_left_alone(session, clock, push_service) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscription = create_subscription(session, user="member-1", scope="all", quota=2)
    batch = PushBatch(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        total=1,
        status="running",
    )
    session.add(batch)
    session.commit()
    log = make_pending_log(session, episode, subscription, batch, created_at=clock.now())

    assert push_service.recover_stale_pending(older_than_minutes=15) == 0
    session.expire_all()
    assert session.get(PushLog, log.id).status == "pending"
    assert session.get(PushBatch, batch.id).status == "running"


def test_recover_with_nothing_to_do_returns_zero(push_service) -> None:
    assert push_service.recover_stale_pending() == 0
