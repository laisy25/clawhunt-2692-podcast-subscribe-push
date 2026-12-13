"""数据模型。

统一约定：所有业务表含 ``id(UUID)`` / ``org_id`` / ``site_id`` / ``created_at`` /
``created_by`` / ``updated_at`` / ``deleted_at``；软删除只置 ``deleted_at``；金额一律以分
存整数（本单只有额度计数，没有金额字段）。

本单核心两张表：

* ``push_batch``：一次节目上线触发的推送批次，记录总量与 sent/failed/skipped/cancelled；
* ``push_log``：每个 (episode_id, user_id) 一条，唯一索引保证同一节目对同一用户至多一次。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class StandardColumns:
    """工单统一要求的公共列。"""

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PodcastShow(StandardColumns, Base):
    """栏目（播客节目系列）。订阅可以指向某个栏目，也可以指向「全部栏目」。"""

    __tablename__ = "podcast_show"

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")

    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="status"),
        Index(
            "uq_podcast_show_slug_live",
            "org_id",
            "slug",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class PodcastEpisode(StandardColumns, Base):
    """单集节目。`status` 由状态机维护，进入 published 时触发推送。"""

    __tablename__ = "podcast_episode"

    show_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_show.id"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    guest_display_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="draft")
    # 首次上线时间（订阅消息「上线时间」字段取这个值，重复上线不改写）
    first_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unpublished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 第几次上线：1、2、3……；推送事件按 (episode, publish_seq) 去重
    publish_seq: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'scheduled', 'published', 'unpublished')", name="status"
        ),
        CheckConstraint("publish_seq >= 0", name="publish_seq"),
        Index(
            "uq_podcast_episode_slug_live",
            "org_id",
            "slug",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_podcast_episode_show_status", "org_id", "show_id", "status"),
    )


class PodcastSubscription(StandardColumns, Base):
    """订阅关系 + 剩余订阅消息次数。

    ``scope='show'`` 时 ``show_id`` 必填；``scope='all'`` 时 ``show_id`` 必须为空。
    一个用户可以对同一栏目同时存在 show 与 all 两条订阅，推送时按 user 去重、优先用 show 的额度。
    """

    __tablename__ = "podcast_subscription"

    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    openid: Mapped[str] = mapped_column(String(64), nullable=False)
    scope: Mapped[str] = mapped_column(String(8), nullable=False)
    show_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_show.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    remaining_quota: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint("scope IN ('show', 'all')", name="scope"),
        CheckConstraint("status IN ('active', 'unsubscribed')", name="status"),
        CheckConstraint("remaining_quota >= 0", name="quota_non_negative"),
        CheckConstraint(
            "(scope = 'show' AND show_id IS NOT NULL) OR (scope = 'all' AND show_id IS NULL)",
            name="scope_show_id",
        ),
        Index(
            "uq_podcast_subscription_user_show_live",
            "org_id",
            "user_id",
            "show_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND scope = 'show'"),
        ),
        Index(
            "uq_podcast_subscription_user_all_live",
            "org_id",
            "user_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND scope = 'all'"),
        ),
        Index("ix_podcast_subscription_show_status", "org_id", "show_id", "status"),
    )


class PushBatch(StandardColumns, Base):
    """一次推送批次。``total`` 是本次解析出的目标用户数（含额度为 0 的人）。"""

    __tablename__ = "push_batch"

    episode_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_episode.id"), nullable=False
    )
    total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    sent: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cancelled: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="running")
    trigger_source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="state_machine")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'cancelled')", name="status"
        ),
        CheckConstraint(
            "total >= 0 AND sent >= 0 AND failed >= 0 AND skipped >= 0 AND cancelled >= 0",
            name="counters_non_negative",
        ),
        CheckConstraint(
            "sent + failed + skipped + cancelled <= total", name="counters_within_total"
        ),
        # 同一节目同时只允许一个进行中的批次：多实例并发触发时第二个直接 409，
        # 不去抢同一批用户。
        Index(
            "uq_push_batch_running_episode",
            "episode_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )


class PushLog(StandardColumns, Base):
    """推送明细：``(episode_id, user_id)`` 唯一。

    唯一约束是"同一节目对同一用户只推一次"的最后一道闸——即使状态机重复触发、
    多个 worker 并发消费，第二次插入也会冲突并被记为 already_pushed。
    """

    __tablename__ = "push_log"

    episode_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_episode.id"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    openid: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("push_batch.id"), nullable=False
    )
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_subscription.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    # 实际调用微信接口的次数（首次 + 重试）；取消/跳过为 0
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    errcode: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(48))
    detail: Mapped[str | None] = mapped_column(Text)
    page_path: Mapped[str | None] = mapped_column(String(200))
    msgid: Mapped[str | None] = mapped_column(String(64))
    first_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped', 'cancelled')", name="status"
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
        UniqueConstraint("episode_id", "user_id", name="uq_push_log_episode_user"),
        Index("ix_push_log_batch_status", "batch_id", "status"),
        Index("ix_push_log_episode_status", "episode_id", "status"),
    )


class DomainEvent(Base):
    """事务性发件箱：状态机写事件，推送监听器消费。"""

    __tablename__ = "domain_event"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'dispatched', 'failed')", name="status"),
        UniqueConstraint("dedupe_key", name="uq_domain_event_dedupe_key"),
        Index("ix_domain_event_pending", "status", "created_at"),
    )


BUSINESS_TABLES = (
    "push_log",
    "push_batch",
    "domain_event",
    "podcast_subscription",
    "podcast_episode",
    "podcast_show",
)
