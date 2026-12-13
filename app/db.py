"""数据库引擎与会话工厂（SQLAlchemy 2 + psycopg 3）。"""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def create_engine_from_url(
    url: str, *, statement_timeout_ms: int = 8000, pool_size: int = 5
) -> Engine:
    """创建带语句超时的引擎。

    语句超时是防打满连接池的第一道闸：推送任务持有短事务，单条 SQL 不允许
    无限期等待行锁/IO。
    """
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=2,
        future=True,
        connect_args={
            "options": f"-c statement_timeout={int(statement_timeout_ms)}",
            "application_name": "podcast-push-2692",
        },
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)
