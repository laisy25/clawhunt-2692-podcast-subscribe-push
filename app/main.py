"""应用装配。

启动即校验配置（缺模板 ID、限速非法、时区错误都直接失败），避免带病上线。
``uvicorn app.main:create_app_from_env --factory`` 是生产启动方式；
测试直接调 :func:`create_app` 并注入真实数据库会话工厂与可脚本化的微信桩。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from .api.routes import router
from .config import ConfigurationError, Settings
from .db import build_session_factory, create_engine_from_url
from .errors import AppError
from .services.listener import EpisodePublishedListener
from .services.push import PushService
from .services.state_machine import EpisodeStateMachine
from .services.wechat import StubAccessTokenProvider, StubSubscribeMessageClient


def create_app(
    *,
    settings: Settings,
    session_factory: Any = None,
    client: Any = None,
    tokens: Any = None,
    limiter: Any = None,
    clock: Any = None,
    sleeper: Any = None,
    push_service: Any = None,
    state_machine: Any = None,
    listener: Any = None,
    drain_limit: int = 20,
) -> FastAPI:
    from .clock import SystemClock, SystemSleeper

    owned_engine = None
    if session_factory is None:
        owned_engine = create_engine_from_url(
            settings.database_url, statement_timeout_ms=settings.statement_timeout_ms
        )
        session_factory = build_session_factory(owned_engine)

    clock = clock or SystemClock()
    sleeper = sleeper or SystemSleeper()
    client = client or StubSubscribeMessageClient(clock=clock)
    tokens = tokens or StubAccessTokenProvider(
        clock=clock, ttl_seconds=settings.token_ttl_seconds
    )
    state_machine = state_machine or EpisodeStateMachine(session_factory, clock)
    push_service = push_service or PushService(
        session_factory,
        settings,
        client,
        tokens,
        limiter=limiter,
        clock=clock,
        sleeper=sleeper,
    )
    listener = listener or EpisodePublishedListener(session_factory, push_service, clock)

    app = FastAPI(
        title="会员空间平台 · 播客上线订阅消息推送",
        version="1.0.0",
        description="节目首次上线时向订阅者推送小程序订阅消息：去重、限速、失败处理。",
    )
    app.state.ctx = {
        "settings": settings,
        "session_factory": session_factory,
        "client": client,
        "tokens": tokens,
        "limiter": push_service.limiter,
        "clock": clock,
        "state_machine": state_machine,
        "push_service": push_service,
        "listener": listener,
        "drain_limit": drain_limit,
    }
    app.state.engine = owned_engine

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_envelope())

    @app.exception_handler(IntegrityError)
    async def _integrity(_: Request, exc: IntegrityError) -> JSONResponse:
        diag = getattr(exc.orig, "diag", None)
        constraint = getattr(diag, "constraint_name", None) if diag is not None else None
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "conflict",
                    "message": "数据库唯一/外键约束冲突",
                    "details": {"constraint": constraint or "unknown"},
                }
            },
        )

    app.include_router(router)
    return app


def create_app_from_env() -> FastAPI:
    """uvicorn --factory 入口：配置只从环境变量来。"""
    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:  # pragma: no cover - 启动期
        raise SystemExit(f"配置错误，拒绝启动：{exc}") from exc
    return create_app(settings=settings)
