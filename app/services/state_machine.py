"""节目状态机：唯一把节目推进到 ``published`` 的地方，并写事务性事件。

推送不直接监听 HTTP，而是监听状态机发出的事件（``domain_event`` 表），
好处是：发布动作与推送解耦，发布失败不会连带推送；事件可按 (episode, publish_seq)
去重，重复消费不会重复推。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..errors import ConflictError, NotFoundError
from ..models import DomainEvent, PodcastEpisode

EVENT_EPISODE_PUBLISHED = "podcast.episode.published"

PUBLISHABLE_STATUSES = ("draft", "scheduled", "unpublished")


class ClockLike(Protocol):
    def now(self) -> Any: ...


@dataclass(frozen=True, slots=True)
class StateChange:
    episode_id: uuid.UUID
    status: str
    publish_seq: int
    event_id: uuid.UUID | None
    first_published_at: Any
    published_at: Any


class EpisodeStateMachine:
    def __init__(self, session_factory: sessionmaker[Session], clock: ClockLike) -> None:
        self._sessions = session_factory
        self._clock = clock

    def publish(self, episode_id: uuid.UUID, *, actor: str = "system") -> StateChange:
        """把节目推进到 published 并写一条发布事件。

        只有 draft / scheduled / unpublished 可以发布；重复发布返回 409，不产生新事件。
        """
        with self._sessions() as session:
            episode = self._load_for_update(session, episode_id)
            if episode.status == "published":
                raise ConflictError(
                    "episode_already_published",
                    "节目已处于 published 状态（状态机拒绝重复发布）",
                    publish_seq=episode.publish_seq,
                )
            if episode.status not in PUBLISHABLE_STATUSES:
                raise ConflictError(
                    "episode_status_invalid",
                    f"节目状态 {episode.status} 不允许发布",
                    status=episode.status,
                )
            now = self._clock.now()
            if episode.first_published_at is None:
                episode.first_published_at = now
            episode.published_at = now
            episode.unpublished_at = None
            episode.publish_seq = int(episode.publish_seq or 0) + 1
            episode.status = "published"
            episode.updated_at = now

            event = DomainEvent(
                event_type=EVENT_EPISODE_PUBLISHED,
                aggregate_type="podcast_episode",
                aggregate_id=episode.id,
                payload={
                    "episode_id": str(episode.id),
                    "org_id": str(episode.org_id),
                    "site_id": str(episode.site_id),
                    "show_id": str(episode.show_id),
                    "slug": episode.slug,
                    "publish_seq": episode.publish_seq,
                    "published_at": now.isoformat(),
                },
                dedupe_key=f"{EVENT_EPISODE_PUBLISHED}:{episode.id}:{episode.publish_seq}",
                status="pending",
            )
            session.add(event)
            session.flush()
            change = StateChange(
                episode_id=episode.id,
                status=episode.status,
                publish_seq=episode.publish_seq,
                event_id=event.id,
                first_published_at=episode.first_published_at,
                published_at=episode.published_at,
            )
            session.commit()
            return change

    def unpublish(
        self, episode_id: uuid.UUID, *, actor: str = "system", reason: str | None = None
    ) -> StateChange:
        """下架节目。只允许 published → unpublished；不写推送事件。"""
        with self._sessions() as session:
            episode = self._load_for_update(session, episode_id)
            if episode.status != "published":
                raise ConflictError(
                    "episode_not_published",
                    "只有 published 状态的节目可以下架",
                    status=episode.status,
                )
            now = self._clock.now()
            episode.status = "unpublished"
            episode.unpublished_at = now
            episode.updated_at = now
            change = StateChange(
                episode_id=episode.id,
                status=episode.status,
                publish_seq=episode.publish_seq,
                event_id=None,
                first_published_at=episode.first_published_at,
                published_at=episode.published_at,
            )
            session.commit()
            return change

    @staticmethod
    def _load_for_update(session: Session, episode_id: uuid.UUID) -> PodcastEpisode:
        episode = session.execute(
            select(PodcastEpisode).where(PodcastEpisode.id == episode_id).with_for_update()
        ).scalar_one_or_none()
        if episode is None or episode.deleted_at is not None:
            raise NotFoundError("episode_not_found", "节目不存在或已删除")
        return episode
