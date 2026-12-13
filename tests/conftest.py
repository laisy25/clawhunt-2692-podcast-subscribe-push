"""测试夹具：真实 PostgreSQL 16 + 真实 Alembic 迁移 + 真实 FastAPI 应用。

不使用 SQLite、不 create_all 绕开迁移：

* 会话级重建测试库并 ``alembic upgrade head``，因此唯一索引、部分索引、CHECK 约束
  都是**数据库层真实生效**的（去重与批次闭合依赖它们）；
* 每个用例前 TRUNCATE 全部业务表；
* 微信订阅消息接口与 access_token 用本单交付的桩替换，故障注入也打在桩上——
  业务代码走的是和线上完全一样的路径，只是外部服务换成了可脚本化的实现。
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Iterator

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.clock import FakeClock  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import BUSINESS_TABLES  # noqa: E402
from app.services.listener import EpisodePublishedListener  # noqa: E402
from app.services.push import PushService  # noqa: E402
from app.services.rate_limit import TokenBucket  # noqa: E402
from app.services.state_machine import EpisodeStateMachine  # noqa: E402
from app.services.wechat import StubAccessTokenProvider, StubSubscribeMessageClient  # noqa: E402

PG = {
    "host": os.environ.get("PODCAST_TEST_PG_HOST", "127.0.0.1"),
    "port": int(os.environ.get("PODCAST_TEST_PG_PORT", "55492")),
    "user": os.environ.get("PODCAST_TEST_PG_USER", "postgres"),
}
DB_NAME = os.environ.get("PODCAST_TEST_DB", "podcast_push_2692_test")
DATABASE_URL = f"postgresql+psycopg://{PG['user']}@{PG['host']}:{PG['port']}/{DB_NAME}"
TEMPLATE_ID = "tmpl-2692-stub-template"

ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
OTHER_ORG_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


def admin_connect() -> psycopg.Connection:
    return psycopg.connect(dbname="postgres", autocommit=True, **PG)


def recreate_database(name: str) -> None:
    with admin_connect() as admin, admin.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (name,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        cur.execute(f'CREATE DATABASE "{name}"')


def alembic_config() -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    os.environ["PODCAST_DATABASE_URL"] = DATABASE_URL
    return config


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    recreate_database(DB_NAME)
    command.upgrade(alembic_config(), "head")
    yield DATABASE_URL


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    eng = create_engine_from_url(database_url)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def factory(engine: Engine) -> sessionmaker[Session]:
    return build_session_factory(engine)


@pytest.fixture(autouse=True)
def clean_tables(engine: Engine) -> Iterator[None]:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(BUSINESS_TABLES)} CASCADE"))
    yield


@pytest.fixture()
def session(factory: sessionmaker[Session]) -> Iterator[Session]:
    db = factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        database_url=DATABASE_URL,
        template_id=TEMPLATE_ID,
        # 测试里把限速调高、退避调小：节流语义由假时钟验证，不靠真等
        rate_limit_per_second=1000.0,
        rate_burst=1,
        max_retries=3,
        retry_base_seconds=0.01,
        retry_multiplier=2.0,
        retry_max_seconds=0.05,
        request_timeout_seconds=2.0,
        title_max_chars=20,
        guest_max_chars=20,
        business_timezone="Asia/Shanghai",
        statement_timeout_ms=8000,
        default_org_id=ORG_ID,
        default_site_id=SITE_ID,
    )


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def client_stub(clock: FakeClock) -> StubSubscribeMessageClient:
    return StubSubscribeMessageClient(clock=clock)


@pytest.fixture()
def tokens(clock: FakeClock) -> StubAccessTokenProvider:
    return StubAccessTokenProvider(clock=clock, ttl_seconds=7200)


@pytest.fixture()
def limiter(settings: Settings, clock: FakeClock) -> TokenBucket:
    return TokenBucket(
        settings.rate_limit_per_second, capacity=settings.rate_burst, clock=clock, sleeper=clock
    )


@pytest.fixture()
def state_machine(factory: sessionmaker[Session], clock: FakeClock) -> EpisodeStateMachine:
    return EpisodeStateMachine(factory, clock)


@pytest.fixture()
def push_service(
    factory: sessionmaker[Session],
    settings: Settings,
    client_stub: StubSubscribeMessageClient,
    tokens: StubAccessTokenProvider,
    limiter: TokenBucket,
    clock: FakeClock,
) -> PushService:
    return PushService(
        factory,
        settings,
        client_stub,
        tokens,
        limiter=limiter,
        clock=clock,
        sleeper=clock,
    )


@pytest.fixture()
def listener(
    factory: sessionmaker[Session], push_service: PushService, clock: FakeClock
) -> EpisodePublishedListener:
    return EpisodePublishedListener(factory, push_service, clock)


@pytest.fixture()
def app(
    settings: Settings,
    factory: sessionmaker[Session],
    client_stub: StubSubscribeMessageClient,
    tokens: StubAccessTokenProvider,
    limiter: TokenBucket,
    clock: FakeClock,
    state_machine: EpisodeStateMachine,
    push_service: PushService,
    listener: EpisodePublishedListener,
):
    return create_app(
        settings=settings,
        session_factory=factory,
        client=client_stub,
        tokens=tokens,
        limiter=limiter,
        clock=clock,
        sleeper=clock,
        push_service=push_service,
        state_machine=state_machine,
        listener=listener,
    )


@pytest.fixture()
def api(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
