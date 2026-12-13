"""播客订阅消息推送：push_batches / push_logs 与依赖表

Revision ID: 2692a1
Revises:
Create Date: 2026-12-06

建表顺序：show → episode → subscription → push_batch → push_log → domain_event。
关键约束：

* ``uq_push_log_episode_user``：同一节目对同一用户只允许一条明细（去重的最后一道闸）；
* ``uq_push_batch_running_episode``：同一节目同时只允许一个 running 批次；
* ``ck_push_batch_counters_within_total``：四个计数之和不得超过 total，配合服务层收口断言；
* ``uq_podcast_subscription_user_show_live`` / ``_all_live``：软删除后可重新订阅。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "2692a1"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _standard_columns() -> list[sa.Column]:
    return [
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "podcast_show",
        *_standard_columns(),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_podcast_show_status"),
    )
    op.create_index("ix_podcast_show_org_id", "podcast_show", ["org_id"])
    op.create_index(
        "uq_podcast_show_slug_live",
        "podcast_show",
        ["org_id", "slug"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "podcast_episode",
        *_standard_columns(),
        sa.Column("show_id", UUID, sa.ForeignKey("podcast_show.id"), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("guest_display_name", sa.String(120), server_default="", nullable=False),
        sa.Column("status", sa.String(16), server_default="draft", nullable=False),
        sa.Column("first_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unpublished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("publish_seq", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'scheduled', 'published', 'unpublished')",
            name="ck_podcast_episode_status",
        ),
        sa.CheckConstraint("publish_seq >= 0", name="ck_podcast_episode_publish_seq"),
    )
    op.create_index("ix_podcast_episode_org_id", "podcast_episode", ["org_id"])
    op.create_index(
        "uq_podcast_episode_slug_live",
        "podcast_episode",
        ["org_id", "slug"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_podcast_episode_show_status",
        "podcast_episode",
        ["org_id", "show_id", "status"],
    )

    op.create_table(
        "podcast_subscription",
        *_standard_columns(),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("openid", sa.String(64), nullable=False),
        sa.Column("scope", sa.String(8), nullable=False),
        sa.Column("show_id", UUID, sa.ForeignKey("podcast_show.id"), nullable=True),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("remaining_quota", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("scope IN ('show', 'all')", name="ck_podcast_subscription_scope"),
        sa.CheckConstraint(
            "status IN ('active', 'unsubscribed')", name="ck_podcast_subscription_status"
        ),
        sa.CheckConstraint(
            "remaining_quota >= 0", name="ck_podcast_subscription_quota_non_negative"
        ),
        sa.CheckConstraint(
            "(scope = 'show' AND show_id IS NOT NULL) OR (scope = 'all' AND show_id IS NULL)",
            name="ck_podcast_subscription_scope_show_id",
        ),
    )
    op.create_index("ix_podcast_subscription_org_id", "podcast_subscription", ["org_id"])
    op.create_index(
        "ix_podcast_subscription_show_status",
        "podcast_subscription",
        ["org_id", "show_id", "status"],
    )
    op.create_index(
        "uq_podcast_subscription_user_show_live",
        "podcast_subscription",
        ["org_id", "user_id", "show_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND scope = 'show'"),
    )
    op.create_index(
        "uq_podcast_subscription_user_all_live",
        "podcast_subscription",
        ["org_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND scope = 'all'"),
    )

    op.create_table(
        "push_batch",
        *_standard_columns(),
        sa.Column("episode_id", UUID, sa.ForeignKey("podcast_episode.id"), nullable=False),
        sa.Column("total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("sent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cancelled", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(16), server_default="running", nullable=False),
        sa.Column(
            "trigger_source", sa.String(32), server_default="state_machine", nullable=False
        ),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'cancelled')",
            name="ck_push_batch_status",
        ),
        sa.CheckConstraint(
            "total >= 0 AND sent >= 0 AND failed >= 0 AND skipped >= 0 AND cancelled >= 0",
            name="ck_push_batch_counters_non_negative",
        ),
        sa.CheckConstraint(
            "sent + failed + skipped + cancelled <= total",
            name="ck_push_batch_counters_within_total",
        ),
    )
    op.create_index("ix_push_batch_org_id", "push_batch", ["org_id"])
    op.create_index(
        "uq_push_batch_running_episode",
        "push_batch",
        ["episode_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "push_log",
        *_standard_columns(),
        sa.Column("episode_id", UUID, sa.ForeignKey("podcast_episode.id"), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("openid", sa.String(64), nullable=False),
        sa.Column("batch_id", UUID, sa.ForeignKey("push_batch.id"), nullable=False),
        sa.Column(
            "subscription_id", UUID, sa.ForeignKey("podcast_subscription.id"), nullable=True
        ),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("errcode", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(48), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("page_path", sa.String(200), nullable=True),
        sa.Column("msgid", sa.String(64), nullable=True),
        sa.Column("first_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped', 'cancelled')",
            name="ck_push_log_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_push_log_attempts"),
        sa.UniqueConstraint("episode_id", "user_id", name="uq_push_log_episode_user"),
    )
    op.create_index("ix_push_log_org_id", "push_log", ["org_id"])
    op.create_index("ix_push_log_batch_status", "push_log", ["batch_id", "status"])
    op.create_index("ix_push_log_episode_status", "push_log", ["episode_id", "status"])

    op.create_table(
        "domain_event",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", UUID, nullable=False),
        sa.Column("payload", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'dispatched', 'failed')", name="ck_domain_event_status"
        ),
        sa.UniqueConstraint("dedupe_key", name="uq_domain_event_dedupe_key"),
    )
    op.create_index("ix_domain_event_pending", "domain_event", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("domain_event")
    op.drop_table("push_log")
    op.drop_table("push_batch")
    op.drop_table("podcast_subscription")
    op.drop_table("podcast_episode")
    op.drop_table("podcast_show")
