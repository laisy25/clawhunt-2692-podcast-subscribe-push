"""数据库层约束：唯一索引、CHECK、公共列，以及迁移可回滚。

这些约束是"去重"和"批次闭合"的最后一道防线，必须在数据库里真实存在——
所以直接从 pg_catalog / information_schema 读，而不是读模型定义。
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import PushBatch, PushLog
from tests.factories import create_episode, create_show, create_subscription

REPO_ROOT = Path(__file__).resolve().parent.parent

PG = {
    "host": os.environ.get("PODCAST_TEST_PG_HOST", "127.0.0.1"),
    "port": int(os.environ.get("PODCAST_TEST_PG_PORT", "55492")),
    "user": os.environ.get("PODCAST_TEST_PG_USER", "postgres"),
}

STANDARD_BUSINESS_TABLES = (
    "podcast_show",
    "podcast_episode",
    "podcast_subscription",
    "push_batch",
    "push_log",
)


def make_batch(session, episode, *, total: int = 1) -> PushBatch:
    batch = PushBatch(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        total=total,
        status="running",
    )
    session.add(batch)
    session.commit()
    return batch


def test_push_log_unique_per_episode_and_user(session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscription = create_subscription(session, user="member-1", scope="all", quota=2)
    batch = make_batch(session, episode)
    first = PushLog(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        user_id=subscription.user_id,
        openid=subscription.openid,
        batch_id=batch.id,
        status="sent",
        attempts=1,
    )
    session.add(first)
    session.commit()

    duplicate = PushLog(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        user_id=subscription.user_id,
        openid=subscription.openid,
        batch_id=batch.id,
        status="sent",
        attempts=1,
    )
    session.add(duplicate)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    count = session.execute(
        text("SELECT count(*) FROM push_log WHERE episode_id = :e"), {"e": episode.id}
    ).scalar_one()
    assert count == 1


def test_only_one_running_batch_per_episode(session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    make_batch(session, episode)
    second = PushBatch(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        total=1,
        status="running",
    )
    session.add(second)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_batch_counters_cannot_exceed_total(session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    batch = make_batch(session, episode, total=1)
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE push_batch SET sent = sent + 2 WHERE id = :b"), {"b": batch.id}
        )
        session.commit()
    session.rollback()


def test_batch_counter_check_allows_exact_close(session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    batch = make_batch(session, episode, total=2)
    session.execute(
        text("UPDATE push_batch SET sent = 1, skipped = 1 WHERE id = :b"), {"b": batch.id}
    )
    session.commit()  # 恰好等于 total 是允许的
    session.expire_all()
    stored = session.get(PushBatch, batch.id)
    assert stored.sent + stored.skipped == stored.total


def test_push_log_status_check(session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    subscription = create_subscription(session, user="member-1", scope="all", quota=2)
    batch = make_batch(session, episode)
    bad = PushLog(
        org_id=episode.org_id,
        site_id=episode.site_id,
        episode_id=episode.id,
        user_id=subscription.user_id,
        openid=subscription.openid,
        batch_id=batch.id,
        status="bogus",
        attempts=1,
    )
    session.add(bad)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_subscription_scope_requires_show_id(session) -> None:
    show = create_show(session)
    from app.models import PodcastSubscription
    from tests.factories import SITE_ID, ORG_ID, uid

    broken = PodcastSubscription(
        org_id=ORG_ID,
        site_id=SITE_ID,
        user_id=uid("user:broken"),
        openid="openid-broken",
        scope="all",
        show_id=show.id,
        status="active",
        remaining_quota=1,
    )
    session.add(broken)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_subscription_quota_non_negative(session) -> None:
    show = create_show(session)
    subscription = create_subscription(session, user="member-1", scope="show", show_id=show.id, quota=1)
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE podcast_subscription SET remaining_quota = -1 WHERE id = :s"),
            {"s": subscription.id},
        )
        session.commit()
    session.rollback()


def test_standard_columns_on_business_tables(session) -> None:
    expected = {
        "id",
        "org_id",
        "site_id",
        "created_at",
        "created_by",
        "updated_at",
        "deleted_at",
    }
    for table in STANDARD_BUSINESS_TABLES:
        columns = set(
            session.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
                {"t": table},
            )
            .scalars()
            .all()
        )
        missing = expected - columns
        assert not missing, f"{table} 缺公共列 {missing}"


def test_key_indexes_exist(session) -> None:
    rows = session.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
    ).all()
    indexes = {name: definition for name, definition in rows}
    for name in (
        "uq_push_log_episode_user",
        "uq_push_batch_running_episode",
        "uq_podcast_subscription_user_show_live",
        "uq_podcast_subscription_user_all_live",
        "uq_podcast_episode_slug_live",
        "uq_podcast_show_slug_live",
        "uq_domain_event_dedupe_key",
    ):
        assert name in indexes, f"缺索引 {name}"
    assert "WHERE" in indexes["uq_push_batch_running_episode"]
    assert "'running'" in indexes["uq_push_batch_running_episode"]


def test_alembic_version_is_head(session) -> None:
    version = session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "2692a1"


def test_migration_downgrade_then_upgrade(monkeypatch) -> None:
    """在独立数据库上验证 downgrade 可回滚、upgrade 可重放。"""
    migration_db = "podcast_push_2692_migration"
    with psycopg.connect(dbname="postgres", autocommit=True, **PG) as admin, admin.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (migration_db,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{migration_db}"')
        cur.execute(f'CREATE DATABASE "{migration_db}"')

    url = f"postgresql+psycopg://{PG['user']}@{PG['host']}:{PG['port']}/{migration_db}"
    monkeypatch.setenv("PODCAST_DATABASE_URL", url)
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "migrations"))

    try:
        command.upgrade(config, "head")
        command.downgrade(config, "base")
        command.upgrade(config, "head")

        with psycopg.connect(dbname=migration_db, **PG) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
            tables = {row[0] for row in cur.fetchall()}
            assert {
                "podcast_show",
                "podcast_episode",
                "podcast_subscription",
                "push_batch",
                "push_log",
                "domain_event",
            } <= tables
            cur.execute("SELECT version_num FROM alembic_version")
            assert cur.fetchone()[0] == "2692a1"
    finally:
        with psycopg.connect(dbname="postgres", autocommit=True, **PG) as admin, admin.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                (migration_db,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{migration_db}"')
