"""测试公共操作：发布 → 排空事件 → 读批次/明细。"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models import PushBatch, PushLog


def publish_and_drain(state_machine, listener, episode_id: uuid.UUID, *, limit: int = 10):
    state_machine.publish(episode_id)
    return listener.drain(limit=limit)


def batches(session, episode_id: uuid.UUID) -> list[PushBatch]:
    session.expire_all()
    return list(
        session.execute(select(PushBatch).where(PushBatch.episode_id == episode_id)).scalars()
    )


def logs(session, episode_id: uuid.UUID) -> list[PushLog]:
    session.expire_all()
    return list(
        session.execute(
            select(PushLog)
            .where(PushLog.episode_id == episode_id)
            .order_by(PushLog.openid)
        ).scalars()
    )


def log_for(session, episode_id: uuid.UUID, user_id: uuid.UUID) -> PushLog:
    session.expire_all()
    return session.execute(
        select(PushLog).where(PushLog.episode_id == episode_id, PushLog.user_id == user_id)
    ).scalar_one()


def statuses(session, episode_id: uuid.UUID) -> dict[str, int]:
    counts: dict[str, int] = {}
    for log in logs(session, episode_id):
        counts[log.status] = counts.get(log.status, 0) + 1
    return counts
