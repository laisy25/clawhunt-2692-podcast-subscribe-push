"""HTTP 接口：状态机发布/下架、推送批次与明细查询、事件排空。

接口只做参数与事务编排，业务规则都在 services 里，便于单测直接调用服务层。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..services import queries

router = APIRouter()


class PublishRequest(BaseModel):
    actor: str | None = Field(default=None, max_length=64)


class UnpublishRequest(BaseModel):
    actor: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=200)


def _ctx(request: Request) -> dict[str, Any]:
    return request.app.state.ctx


@router.get("/healthz", tags=["ops"])
def healthz(request: Request) -> dict[str, Any]:
    return {"status": "ok", "service": "podcast-push-2692", "version": "1.0.0"}


@router.post("/api/podcast/episodes/{episode_id}/publish", tags=["podcast"])
def publish_episode(
    episode_id: uuid.UUID, request: Request, body: PublishRequest | None = None
) -> dict[str, Any]:
    ctx = _ctx(request)
    change = ctx["state_machine"].publish(episode_id, actor=(body.actor if body else "system"))
    batches = ctx["listener"].drain(limit=ctx["drain_limit"])
    return {
        "episode": queries.episode_view(ctx["session_factory"], episode_id),
        "publish_seq": change.publish_seq,
        "batches": [b.as_dict() for b in batches],
    }


@router.post("/api/podcast/episodes/{episode_id}/unpublish", tags=["podcast"])
def unpublish_episode(
    episode_id: uuid.UUID, request: Request, body: UnpublishRequest | None = None
) -> dict[str, Any]:
    ctx = _ctx(request)
    change = ctx["state_machine"].unpublish(
        episode_id,
        actor=(body.actor if body else "system"),
        reason=(body.reason if body else None),
    )
    return {
        "episode": queries.episode_view(ctx["session_factory"], episode_id),
        "status": change.status,
    }


@router.post("/api/podcast/push/drain", tags=["podcast"])
def drain_events(request: Request, limit: int = 20) -> dict[str, Any]:
    ctx = _ctx(request)
    summaries = ctx["listener"].drain(limit=min(max(limit, 1), 200))
    return {
        "handled": len(summaries),
        "pending_remaining": ctx["listener"].pending_count(),
        "batches": [s.as_dict() for s in summaries],
    }


@router.get("/api/podcast/episodes/{episode_id}/push-batches", tags=["podcast"])
def get_push_batches(episode_id: uuid.UUID, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    episode = queries.episode_view(ctx["session_factory"], episode_id)
    if episode is None:
        from ..errors import NotFoundError

        raise NotFoundError("episode_not_found", "节目不存在或已删除")
    return {
        "episode_id": str(episode_id),
        "items": queries.list_batches(ctx["session_factory"], episode_id),
    }


@router.get("/api/podcast/episodes/{episode_id}/push-logs", tags=["podcast"])
def get_push_logs(episode_id: uuid.UUID, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    episode = queries.episode_view(ctx["session_factory"], episode_id)
    if episode is None:
        from ..errors import NotFoundError

        raise NotFoundError("episode_not_found", "节目不存在或已删除")
    return {
        "episode_id": str(episode_id),
        "items": queries.list_logs(ctx["session_factory"], episode_id),
    }
