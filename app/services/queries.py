"""只读查询：给 HTTP 接口与证据脚本复用（不写业务逻辑）。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models import PodcastEpisode, PodcastShow, PushBatch, PushLog

ISO = "%Y-%m-%dT%H:%M:%S%z"


def _dt(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def episode_view(session_factory: sessionmaker[Session], episode_id: uuid.UUID) -> dict[str, Any] | None:
    with session_factory() as session:
        episode = session.get(PodcastEpisode, episode_id)
        if episode is None or episode.deleted_at is not None:
            return None
        show = session.get(PodcastShow, episode.show_id)
        return {
            "id": str(episode.id),
            "org_id": str(episode.org_id),
            "site_id": str(episode.site_id),
            "show_id": str(episode.show_id),
            "show_title": show.title if show is not None else None,
            "slug": episode.slug,
            "title": episode.title,
            "guest_display_name": episode.guest_display_name,
            "status": episode.status,
            "publish_seq": episode.publish_seq,
            "first_published_at": _dt(episode.first_published_at),
            "published_at": _dt(episode.published_at),
            "unpublished_at": _dt(episode.unpublished_at),
        }


def list_batches(
    session_factory: sessionmaker[Session], episode_id: uuid.UUID, *, limit: int = 20
) -> list[dict[str, Any]]:
    with session_factory() as session:
        rows = session.execute(
            select(PushBatch)
            .where(PushBatch.episode_id == episode_id)
            .order_by(PushBatch.started_at, PushBatch.id)
            .limit(limit)
        ).scalars()
        return [
            {
                "batch_id": str(row.id),
                "episode_id": str(row.episode_id),
                "total": row.total,
                "sent": row.sent,
                "failed": row.failed,
                "skipped": row.skipped,
                "cancelled": row.cancelled,
                "accounted": row.sent + row.failed + row.skipped + row.cancelled,
                "status": row.status,
                "trigger_source": row.trigger_source,
                "started_at": _dt(row.started_at),
                "finished_at": _dt(row.finished_at),
            }
            for row in rows
        ]


def list_logs(
    session_factory: sessionmaker[Session], episode_id: uuid.UUID, *, limit: int = 500
) -> list[dict[str, Any]]:
    with session_factory() as session:
        rows = session.execute(
            select(PushLog)
            .where(PushLog.episode_id == episode_id)
            .order_by(PushLog.created_at, PushLog.user_id)
            .limit(limit)
        ).scalars()
        return [
            {
                "user_id": str(row.user_id),
                "openid": row.openid,
                "status": row.status,
                "attempts": row.attempts,
                "error_code": row.error_code,
                "errcode": row.errcode,
                "msgid": row.msgid,
                "page_path": row.page_path,
                "batch_id": str(row.batch_id),
            }
            for row in rows
        ]
