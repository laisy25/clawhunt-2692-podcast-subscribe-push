"""状态机：唯一把节目推进到 published 的地方，并写事务性发布事件。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.errors import ConflictError, NotFoundError
from app.models import DomainEvent
from tests.factories import create_episode, create_show


def events(session) -> list[DomainEvent]:
    session.expire_all()
    return list(session.execute(select(DomainEvent).order_by(DomainEvent.created_at)).scalars())


def test_publish_sets_status_and_seq(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    change = state_machine.publish(episode.id, actor="editor-1")
    assert change.status == "published"
    assert change.publish_seq == 1
    session.expire_all()
    refreshed = session.get(type(episode), episode.id)
    assert refreshed.status == "published"
    assert refreshed.publish_seq == 1
    assert refreshed.published_at is not None
    assert refreshed.unpublished_at is None


def test_publish_writes_pending_event(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    rows = events(session)
    assert len(rows) == 1
    event = rows[0]
    assert event.event_type == "podcast.episode.published"
    assert event.aggregate_id == episode.id
    assert event.status == "pending"
    assert event.dedupe_key == f"podcast.episode.published:{episode.id}:1"
    assert event.payload["slug"] == "ep-001"
    assert event.payload["publish_seq"] == 1


def test_publish_uses_injected_clock(session, state_machine, clock) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    change = state_machine.publish(episode.id)
    assert change.published_at == clock.now()


def test_publish_twice_conflicts(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    with pytest.raises(ConflictError) as excinfo:
        state_machine.publish(episode.id)
    assert excinfo.value.code == "episode_already_published"
    assert excinfo.value.status_code == 409
    assert len(events(session)) == 1  # 没有产生第二条事件


def test_publish_after_unpublish_bumps_seq(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    state_machine.unpublish(episode.id, reason="内容返工")
    change = state_machine.publish(episode.id)
    assert change.publish_seq == 2
    rows = events(session)
    assert len(rows) == 2
    assert rows[0].dedupe_key != rows[1].dedupe_key


def test_first_published_at_kept_across_republish(session, state_machine, clock) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    first = state_machine.publish(episode.id)
    clock.advance(3600)
    state_machine.unpublish(episode.id)
    second = state_machine.publish(episode.id)
    assert second.first_published_at == first.first_published_at
    assert second.published_at > first.published_at


def test_unpublish_sets_status_and_time(session, state_machine, clock) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    clock.advance(60)
    change = state_machine.unpublish(episode.id, actor="editor-1", reason="内容返工")
    assert change.status == "unpublished"
    session.expire_all()
    refreshed = session.get(type(episode), episode.id)
    assert refreshed.status == "unpublished"
    assert refreshed.unpublished_at == clock.now()


def test_unpublish_when_draft_conflicts(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    with pytest.raises(ConflictError) as excinfo:
        state_machine.unpublish(episode.id)
    assert excinfo.value.code == "episode_not_published"


def test_unpublish_twice_conflicts(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    state_machine.unpublish(episode.id)
    with pytest.raises(ConflictError):
        state_machine.unpublish(episode.id)


def test_unpublish_does_not_write_event(session, state_machine) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    state_machine.publish(episode.id)
    state_machine.unpublish(episode.id)
    assert len(events(session)) == 1  # 只有发布事件


def test_publish_unknown_episode_raises_not_found(state_machine) -> None:
    import uuid

    with pytest.raises(NotFoundError) as excinfo:
        state_machine.publish(uuid.uuid4())
    assert excinfo.value.code == "episode_not_found"


def test_publish_soft_deleted_episode_raises_not_found(session, state_machine, clock) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    episode.deleted_at = clock.now()
    session.commit()
    with pytest.raises(NotFoundError):
        state_machine.publish(episode.id)


@pytest.mark.parametrize("status", ["draft", "scheduled", "unpublished"])
def test_publishable_statuses(session, state_machine, status) -> None:
    show = create_show(session, slug=f"show-{status}")
    episode = create_episode(session, show, status=status)
    change = state_machine.publish(episode.id)
    assert change.status == "published"
