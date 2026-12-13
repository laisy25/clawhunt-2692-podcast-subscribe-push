"""推送编排：解析订阅者 → 建批次 → 逐条发送（限速/重试/去重/取消）→ 收口计数。

设计要点（对应四条验收）：

1. **去重**：``push_log`` 在 ``(episode_id, user_id)`` 上有唯一索引。触发前先查、
   写明细时再靠唯一索引兜底，所以"同一节目触发两次只收到 1 条"不依赖调用方幂等。
2. **额度**：额度为 0 的用户先落 ``skipped/quota_exhausted`` 明细，**不调用发送接口**；
   发送成功在同一事务里 ``remaining_quota - 1``；用户拒收（默认 43101/43104）把额度置 0。
3. **重试**：网络错误/超时/5xx 走指数退避，首次调用 + 最多 ``max_retries``(默认 3) 次重试；
   其他 4xx 记 failed 且不重试。
4. **取消**：每条发送前重新读节目状态；推送中途下架时，当前与剩余未发送的都记
   ``cancelled``，并在收口时断言 ``sent+failed+skipped+cancelled == total``。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings
from ..errors import (
    ConflictError,
    NotFoundError,
    PushInvariantError,
    WeChatPermanentError,
    WeChatRejectedError,
    WeChatRetryableError,
)
from ..models import PodcastEpisode, PodcastSubscription, PushBatch, PushLog
from .rate_limit import TokenBucket
from .wechat import AccessTokenProvider, SubscribeMessageClient, build_subscribe_payload

logger = logging.getLogger("podcast.push")

WORKER_ACTOR = "push-worker"


class Outcome(StrEnum):
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class PushTarget:
    user_id: uuid.UUID
    openid: str
    subscription_id: uuid.UUID
    remaining_quota: int
    scope: str


@dataclass(frozen=True, slots=True)
class EpisodeSnapshot:
    episode_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    show_id: uuid.UUID
    slug: str
    page_path: str
    data: dict[str, dict[str, str]]


@dataclass(frozen=True, slots=True)
class PushSummary:
    batch_id: uuid.UUID
    episode_id: uuid.UUID
    total: int
    sent: int
    failed: int
    skipped: int
    cancelled: int
    status: str

    @property
    def accounted(self) -> int:
        return self.sent + self.failed + self.skipped + self.cancelled

    def as_dict(self) -> dict[str, Any]:
        return {
            "batch_id": str(self.batch_id),
            "episode_id": str(self.episode_id),
            "total": self.total,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
            "cancelled": self.cancelled,
            "status": self.status,
        }


class PushService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        client: SubscribeMessageClient,
        tokens: AccessTokenProvider,
        *,
        limiter: TokenBucket | None = None,
        clock: Any = None,
        sleeper: Any = None,
    ) -> None:
        self._sessions = session_factory
        self.settings = settings
        self.client = client
        self.tokens = tokens
        self._clock = clock
        self._sleeper = sleeper
        self._tz = ZoneInfo(settings.business_timezone)
        if limiter is None:
            from ..clock import SystemClock, SystemSleeper

            limiter = TokenBucket(
                settings.rate_limit_per_second,
                capacity=settings.rate_burst,
                clock=clock or SystemClock(),
                sleeper=sleeper or SystemSleeper(),
            )
        self.limiter = limiter

    # -- 对外入口 ------------------------------------------------------------
    def trigger(self, episode_id: uuid.UUID, *, source: str = "state_machine") -> PushSummary:
        """为已上线的节目创建并执行一个推送批次。"""
        with self._sessions() as session:
            episode = session.get(PodcastEpisode, episode_id)
            if episode is None or episode.deleted_at is not None:
                raise NotFoundError("episode_not_found", "节目不存在或已删除")
            if episode.status != "published":
                raise ConflictError(
                    "episode_not_published",
                    "节目不在 published 状态，不能触发订阅消息推送",
                    status=episode.status,
                )
            running = session.execute(
                select(PushBatch.id).where(
                    PushBatch.episode_id == episode_id, PushBatch.status == "running"
                )
            ).scalar_one_or_none()
            if running is not None:
                raise ConflictError(
                    "push_already_running",
                    "该节目已有进行中的推送批次",
                    batch_id=str(running),
                )
            targets = self._resolve_targets(session, episode)
            snapshot = self._snapshot(episode)
            batch = PushBatch(
                org_id=episode.org_id,
                site_id=episode.site_id,
                episode_id=episode.id,
                total=len(targets),
                status="running",
                trigger_source=source,
                created_by=WORKER_ACTOR,
            )
            session.add(batch)
            try:
                session.flush()
            except IntegrityError as exc:  # 并发触发：唯一索引兜底
                session.rollback()
                raise ConflictError(
                    "push_already_running", "该节目已有进行中的推送批次（并发触发被唯一索引拦下）"
                ) from exc
            batch_id = batch.id
            session.commit()

        logger.info("push batch %s 开始：episode=%s total=%d", batch_id, episode_id, len(targets))
        for index, target in enumerate(targets):
            outcome = self._process_target(batch_id, snapshot, target)
            if outcome is Outcome.CANCELLED:
                # 节目已下架：本批剩余未发送的一律取消，保证 total 可闭合
                for rest in targets[index + 1 :]:
                    self._finalize(
                        batch_id=batch_id,
                        snapshot=snapshot,
                        target=rest,
                        outcome=Outcome.CANCELLED,
                        attempts=0,
                        error_code="episode_unpublished",
                        detail="节目在推送进行中被下架，剩余未发送",
                    )
                break

        return self._close_batch(batch_id)

    def recover_stale_pending(self, *, older_than_minutes: int = 15) -> int:
        """把中断遗留的 ``pending`` 明细收口为 failed，并把批次计数与状态补平。

        worker 在"已抢占、未落结果"之间崩溃时会留下 pending 行；唯一索引会阻止重发，
        所以必须有一个可重跑的收口动作，否则批次永远停在 running。
        """
        cutoff = self._now() - timedelta(minutes=older_than_minutes)
        affected: set[uuid.UUID] = set()
        with self._sessions() as session:
            rows = session.execute(
                select(PushLog.batch_id, func.count())
                .where(PushLog.status == "pending", PushLog.created_at < cutoff)
                .group_by(PushLog.batch_id)
            ).all()
            for batch_id, count in rows:
                affected.add(batch_id)
                session.execute(
                    update(PushBatch)
                    .where(PushBatch.id == batch_id)
                    .values(failed=PushBatch.failed + int(count))
                )
            result = session.execute(
                update(PushLog)
                .where(PushLog.status == "pending", PushLog.created_at < cutoff)
                .values(
                    status="failed",
                    error_code="stale_pending",
                    detail="worker 中断遗留，收口为 failed",
                    finished_at=self._now(),
                )
            )
            session.commit()
            recovered = result.rowcount or 0
        for batch_id in affected:
            self._close_batch(batch_id, allow_running=True)
        return int(recovered)

    # -- 解析 ----------------------------------------------------------------
    def _resolve_targets(self, session: Session, episode: PodcastEpisode) -> list[PushTarget]:
        """订阅了该栏目或"全部栏目"的 active 用户，按 user 去重（show 优先）。

        额度为 0 的用户也要解析出来——他们要计入 ``skipped``，所以不能在这一步过滤掉。
        """
        stmt = (
            select(
                PodcastSubscription.id,
                PodcastSubscription.user_id,
                PodcastSubscription.openid,
                PodcastSubscription.scope,
                PodcastSubscription.remaining_quota,
            )
            .where(
                PodcastSubscription.org_id == episode.org_id,
                PodcastSubscription.deleted_at.is_(None),
                PodcastSubscription.status == "active",
                (
                    (PodcastSubscription.scope == "all")
                    | (
                        (PodcastSubscription.scope == "show")
                        & (PodcastSubscription.show_id == episode.show_id)
                    )
                ),
            )
            .order_by(
                PodcastSubscription.user_id,
                # show 级订阅优先：额度按更具体的那条扣
                (PodcastSubscription.scope == "show").desc(),
            )
        )
        targets: list[PushTarget] = []
        seen: set[uuid.UUID] = set()
        for row in session.execute(stmt):
            if row.user_id in seen:
                continue
            seen.add(row.user_id)
            targets.append(
                PushTarget(
                    user_id=row.user_id,
                    openid=row.openid,
                    subscription_id=row.id,
                    remaining_quota=row.remaining_quota,
                    scope=row.scope,
                )
            )
        return targets

    def _snapshot(self, episode: PodcastEpisode) -> EpisodeSnapshot:
        published_at = episode.first_published_at or episode.published_at or self._now()
        data = build_subscribe_payload(
            title=episode.title,
            guest_display_name=episode.guest_display_name,
            published_at=published_at,
            business_tz=self._tz,
            title_max_chars=self.settings.title_max_chars,
            guest_max_chars=self.settings.guest_max_chars,
        )
        return EpisodeSnapshot(
            episode_id=episode.id,
            org_id=episode.org_id,
            site_id=episode.site_id,
            show_id=episode.show_id,
            slug=episode.slug,
            page_path=self.settings.page_path_template.format(slug=episode.slug),
            data=data,
        )

    # -- 单条处理 ------------------------------------------------------------
    def _process_target(
        self, batch_id: uuid.UUID, snapshot: EpisodeSnapshot, target: PushTarget
    ) -> Outcome:
        with self._sessions() as session:
            status = self._read_status(session, snapshot.episode_id)
            if status is None:
                raise NotFoundError("episode_not_found", "节目已不存在")
            if status != "published":
                return self._finalize(
                    batch_id=batch_id,
                    snapshot=snapshot,
                    target=target,
                    outcome=Outcome.CANCELLED,
                    attempts=0,
                    error_code="episode_unpublished",
                    detail="发送前发现节目已下架",
                )
            if self._log_exists(session, snapshot.episode_id, target.user_id):
                return self._finalize(
                    batch_id=batch_id,
                    snapshot=snapshot,
                    target=target,
                    outcome=Outcome.SKIPPED,
                    attempts=0,
                    error_code="already_pushed",
                    detail="该节目已向此用户推送过（节目下架后重新上线不重复推送）",
                )
            if target.remaining_quota <= 0:
                return self._finalize(
                    batch_id=batch_id,
                    snapshot=snapshot,
                    target=target,
                    outcome=Outcome.SKIPPED,
                    attempts=0,
                    error_code="quota_exhausted",
                    detail="剩余订阅消息次数为 0，未调用发送接口",
                )
            # 抢占：先落 pending 明细，唯一索引保证并发下只有一个人能发
            claim = PushLog(
                org_id=snapshot.org_id,
                site_id=snapshot.site_id,
                episode_id=snapshot.episode_id,
                user_id=target.user_id,
                openid=target.openid,
                batch_id=batch_id,
                subscription_id=target.subscription_id,
                status="pending",
                attempts=0,
                page_path=snapshot.page_path,
                created_by=WORKER_ACTOR,
            )
            session.add(claim)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                return self._finalize(
                    batch_id=batch_id,
                    snapshot=snapshot,
                    target=target,
                    outcome=Outcome.SKIPPED,
                    attempts=0,
                    error_code="already_pushed",
                    detail="并发抢占失败：该用户已有明细（唯一索引兜底）",
                    insert_log=False,
                )
            log_id = claim.id
            first_attempt_at = self._now()
            session.commit()

        # 慢 IO 不占数据库事务
        outcome, meta = self._deliver(snapshot, target)
        self._finalize(
            batch_id=batch_id,
            snapshot=snapshot,
            target=target,
            outcome=outcome,
            log_id=log_id,
            first_attempt_at=first_attempt_at,
            **meta,
        )
        return outcome

    def _deliver(
        self, snapshot: EpisodeSnapshot, target: PushTarget
    ) -> tuple[Outcome, dict[str, Any]]:
        max_attempts = 1 + self.settings.max_retries
        attempts = 0
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            self.limiter.acquire()
            try:
                token = self.tokens.get_token()
                result = self.client.send(
                    openid=target.openid,
                    template_id=self.settings.template_id,
                    page_path=snapshot.page_path,
                    data=snapshot.data,
                    token=token,
                )
                return Outcome.SENT, {"attempts": attempts, "msgid": result.msgid}
            except WeChatRejectedError as exc:
                return Outcome.SKIPPED, {
                    "attempts": attempts,
                    "error_code": "user_rejected",
                    "errcode": exc.errcode,
                    "detail": f"用户拒收（errcode={exc.errcode}），额度置 0 不再重试",
                }
            except WeChatPermanentError as exc:
                return Outcome.FAILED, {
                    "attempts": attempts,
                    "error_code": "wechat_4xx",
                    "errcode": exc.errcode,
                    "detail": f"微信返回 4xx（errcode={exc.errcode}），不重试",
                }
            except WeChatRetryableError as exc:
                last_error = exc
                if attempt >= max_attempts:
                    break
                # 重试前先看节目是否还在线：已下架就没必要再打接口
                if self._current_status(snapshot.episode_id) != "published":
                    return Outcome.CANCELLED, {
                        "attempts": attempts,
                        "error_code": "episode_unpublished",
                        "detail": "重试等待期间节目被下架",
                    }
                delay = min(
                    self.settings.retry_base_seconds
                    * (self.settings.retry_multiplier ** (attempt - 1)),
                    self.settings.retry_max_seconds,
                )
                logger.info(
                    "发送失败将重试：openid=%s attempt=%d/%d delay=%.3fs err=%s",
                    target.openid,
                    attempt,
                    max_attempts,
                    delay,
                    exc.message,
                )
                if self._sleeper is None:  # pragma: no cover - 默认已注入
                    raise
                self._sleeper.sleep(delay)
        return Outcome.FAILED, {
            "attempts": attempts,
            "error_code": "retry_exhausted",
            "errcode": getattr(last_error, "errcode", None),
            "detail": f"网络/5xx 重试 {attempts - 1} 次后仍失败：{last_error}",
        }

    # -- 落库 ----------------------------------------------------------------
    def _finalize(
        self,
        *,
        batch_id: uuid.UUID,
        snapshot: EpisodeSnapshot,
        target: PushTarget,
        outcome: Outcome,
        attempts: int,
        error_code: str | None = None,
        errcode: int | None = None,
        detail: str | None = None,
        msgid: str | None = None,
        log_id: uuid.UUID | None = None,
        first_attempt_at: Any = None,
        insert_log: bool = True,
    ) -> Outcome:
        now = self._now()
        with self._sessions() as session:
            if log_id is not None:
                session.execute(
                    update(PushLog)
                    .where(PushLog.id == log_id)
                    .values(
                        status=outcome.value,
                        attempts=attempts,
                        errcode=errcode,
                        error_code=error_code,
                        detail=detail,
                        msgid=msgid,
                        finished_at=now,
                    )
                )
            elif insert_log:
                row = PushLog(
                    org_id=snapshot.org_id,
                    site_id=snapshot.site_id,
                    episode_id=snapshot.episode_id,
                    user_id=target.user_id,
                    openid=target.openid,
                    batch_id=batch_id,
                    subscription_id=target.subscription_id,
                    status=outcome.value,
                    attempts=attempts,
                    errcode=errcode,
                    error_code=error_code,
                    detail=detail,
                    page_path=snapshot.page_path,
                    created_by=WORKER_ACTOR,
                    first_attempt_at=first_attempt_at,
                    finished_at=now,
                )
                session.add(row)
                try:
                    session.flush()
                except IntegrityError:
                    session.rollback()
                    # 明细已存在（并发/重复触发）：本次只记 skipped，不重复发
                    self._bump(session, batch_id, Outcome.SKIPPED)
                    session.commit()
                    return Outcome.SKIPPED

            if outcome is Outcome.SENT:
                session.execute(
                    update(PodcastSubscription)
                    .where(
                        PodcastSubscription.id == target.subscription_id,
                        PodcastSubscription.remaining_quota > 0,
                    )
                    .values(remaining_quota=PodcastSubscription.remaining_quota - 1)
                )
            elif outcome is Outcome.SKIPPED and error_code == "user_rejected":
                session.execute(
                    update(PodcastSubscription)
                    .where(PodcastSubscription.id == target.subscription_id)
                    .values(remaining_quota=0)
                )
            self._bump(session, batch_id, outcome)
            session.commit()
        return outcome

    @staticmethod
    def _bump(session: Session, batch_id: uuid.UUID, outcome: Outcome) -> None:
        column = getattr(PushBatch, outcome.value)
        session.execute(
            update(PushBatch).where(PushBatch.id == batch_id).values({column: column + 1})
        )

    def _close_batch(self, batch_id: uuid.UUID, *, allow_running: bool = False) -> PushSummary:
        with self._sessions() as session:
            row = session.get(PushBatch, batch_id)
            if row is None:
                raise PushInvariantError(f"批次 {batch_id} 不存在")
            accounted = row.sent + row.failed + row.skipped + row.cancelled
            if accounted > row.total:
                raise PushInvariantError(
                    f"批次 {batch_id} 计数越界：{accounted} > total {row.total}"
                )
            if accounted == row.total:
                if row.cancelled:
                    status = "cancelled"
                elif row.failed:
                    status = "partial"
                else:
                    status = "completed"
            else:
                if not allow_running:
                    raise PushInvariantError(
                        f"批次 {batch_id} 未闭合：{accounted} != total {row.total}"
                    )
                status = row.status
            session.execute(
                update(PushBatch)
                .where(PushBatch.id == batch_id)
                .values(status=status, finished_at=self._now() if accounted == row.total else row.finished_at)
            )
            session.commit()
            summary = PushSummary(
                batch_id=row.id,
                episode_id=row.episode_id,
                total=row.total,
                sent=row.sent,
                failed=row.failed,
                skipped=row.skipped,
                cancelled=row.cancelled,
                status=status,
            )
        logger.info("push batch %s 收口：%s", batch_id, summary.as_dict())
        return summary

    # -- 小工具 --------------------------------------------------------------
    @staticmethod
    def _log_exists(session: Session, episode_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        found = session.execute(
            select(PushLog.id).where(
                PushLog.episode_id == episode_id, PushLog.user_id == user_id
            )
        ).scalar_one_or_none()
        return found is not None

    @staticmethod
    def _read_status(session: Session, episode_id: uuid.UUID) -> str | None:
        return session.execute(
            select(PodcastEpisode.status).where(PodcastEpisode.id == episode_id)
        ).scalar_one_or_none()

    def _current_status(self, episode_id: uuid.UUID) -> str | None:
        with self._sessions() as session:
            return self._read_status(session, episode_id)

    def _now(self) -> Any:
        if self._clock is not None:
            return self._clock.now()
        from datetime import UTC, datetime

        return datetime.now(UTC)
