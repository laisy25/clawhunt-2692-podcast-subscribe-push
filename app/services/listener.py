"""发布事件监听器：消费 ``domain_event`` 里的 ``podcast.episode.published``。

多实例安全：用 ``SELECT ... FOR UPDATE SKIP LOCKED`` 领事件，同一事件只会被一个 worker
领走；即使两个 worker 同时领到（极端情况），``push_log`` 的 ``(episode_id, user_id)``
唯一索引也会让第二份推送退化为 skipped，不会真的发第二条。

事件行锁在推送期间持有——它是"事件级"的锁，只挡住同一事件的其他消费者（SKIP LOCKED
直接跳过），不阻塞业务表；推送自身的数据库写入仍然走独立短事务。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Protocol

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from ..errors import AppError, ConflictError
from ..models import DomainEvent
from .push import PushService, PushSummary

logger = logging.getLogger("podcast.listener")

# 事件已无推送价值但可以安全消费掉的情况
CONSUMABLE_CONFLICT_CODES = frozenset({"episode_not_published", "push_already_running"})


class ListenerClock(Protocol):
    def now(self) -> Any: ...


class EpisodePublishedListener:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        push_service: PushService,
        clock: ListenerClock,
    ) -> None:
        self._sessions = session_factory
        self._push = push_service
        self._clock = clock

    def pending_count(self) -> int:
        with self._sessions() as session:
            return int(
                session.execute(
                    select(func.count()).select_from(DomainEvent).where(
                        DomainEvent.status == "pending"
                    )
                ).scalar_one()
            )

    def drain(self, *, limit: int = 20) -> list[PushSummary]:
        """把当前待处理的发布事件消费掉，返回本次产生的批次汇总。"""
        summaries: list[PushSummary] = []
        for _ in range(max(1, limit)):
            with self._sessions() as session:
                event = session.execute(
                    select(DomainEvent)
                    .where(DomainEvent.status == "pending")
                    .order_by(DomainEvent.created_at, DomainEvent.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if event is None:
                    session.rollback()
                    break
                payload = dict(event.payload or {})
                event_id = event.id
                event.attempts = int(event.attempts or 0) + 1
                episode_id = uuid.UUID(str(payload.get("episode_id")))
                try:
                    summary = self._push.trigger(episode_id, source="state_machine")
                except ConflictError as exc:
                    if exc.code in CONSUMABLE_CONFLICT_CODES:
                        # 事件已无推送价值：节目在上线后又被下架 / 已有进行中的批次。
                        # 消费掉事件（不重投），避免毒丸事件堵住队列。
                        event.status = "dispatched"
                        event.dispatched_at = self._clock.now()
                        event.last_error = exc.code
                        session.commit()
                        logger.info("事件 %s 消费但不建批次：%s", event_id, exc.code)
                        continue
                    session.rollback()
                    self._mark_failed(event_id, exc)
                    continue
                except Exception as exc:  # noqa: BLE001 - 单事件失败不能拖垮队列
                    session.rollback()
                    self._mark_failed(event_id, exc)
                    continue
                event.status = "dispatched"
                event.dispatched_at = self._clock.now()
                event.last_error = None
                session.commit()
                logger.info(
                    "事件 %s 已消费：batch=%s total=%d", event_id, summary.batch_id, summary.total
                )
                summaries.append(summary)
        return summaries

    def _mark_failed(self, event_id: uuid.UUID, exc: Exception) -> None:
        detail = str(exc)
        if isinstance(exc, AppError):
            detail = f"{exc.code}: {exc.message}"
        with self._sessions() as session:
            session.execute(
                update(DomainEvent)
                .where(DomainEvent.id == event_id)
                .values(status="failed", last_error=detail[:500])
            )
            session.commit()
        logger.error("事件 %s 处理失败：%s", event_id, detail)
