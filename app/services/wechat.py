"""微信小程序订阅消息客户端 + access_token 提供者（本单交付桩实现）。

真实调用形如 ``POST https://api.weixin.qq.com/cgi-bin/message/subscribe/send``，
请求体为 ``{"touser": openid, "template_id": ..., "page": ..., "data": {...}}``。
本单只交付 :class:`SubscribeMessageClient` 协议与可脚本化的桩，
上线时用同一协议替换为真实 HTTP 实现即可，业务侧代码不动。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..clock import Clock, SystemClock, format_publish_time
from ..errors import WeChatPermanentError, WeChatRejectedError, WeChatRetryableError

# 模板字段键：thing1=节目标题 / name2=嘉宾显示名 / time3=上线时间。
TITLE_FIELD = "thing1"
GUEST_FIELD = "name2"
TIME_FIELD = "time3"


def _collapse(value: str) -> str:
    return " ".join(value.split())


def truncate_field(value: str, limit: int) -> str:
    """按字符（code point）截断到 ``limit``，并压缩空白。

    微信 thing/name 类字段上限 20 个字符，超长会整条消息报 47003 被拒；
    因此在构造阶段就截断，而不是把错误留到接口返回。
    """
    if limit <= 0:  # pragma: no cover - Settings 已阻止
        raise ValueError("limit 必须为正")
    return _collapse(value)[:limit]


def build_subscribe_payload(
    *,
    title: str,
    guest_display_name: str,
    published_at: Any,
    business_tz: Any,
    title_max_chars: int = 20,
    guest_max_chars: int = 20,
) -> dict[str, dict[str, str]]:
    """构造订阅消息模板数据。"""
    return {
        TITLE_FIELD: {"value": truncate_field(title, title_max_chars)},
        GUEST_FIELD: {"value": truncate_field(guest_display_name, guest_max_chars)},
        TIME_FIELD: {"value": format_publish_time(published_at, business_tz)},
    }


@dataclass(frozen=True, slots=True)
class SendCall:
    """一次真实调用的入参快照（桩记录下来供测试与证据使用）。"""

    openid: str
    template_id: str
    page_path: str
    data: dict[str, dict[str, str]]
    token: str
    mini_program_state: str
    at: float


@dataclass(frozen=True, slots=True)
class SendResult:
    msgid: str


class SubscribeMessageClient(Protocol):
    def send(
        self,
        *,
        openid: str,
        template_id: str,
        page_path: str,
        data: dict[str, dict[str, str]],
        token: str,
        mini_program_state: str = "formal",
    ) -> SendResult: ...


class AccessTokenProvider(Protocol):
    def get_token(self) -> str: ...


class StubAccessTokenProvider:
    """小程序基础服务的 access_token 桩：带 TTL 缓存，可注入获取失败。

    真实实现走 ``GET /cgi-bin/token?grant_type=client_credential``，凭据由环境变量注入，
    并且必须做全局单例缓存——access_token 有调用频率限制，逐条消息去取会被限流。
    """

    def __init__(
        self,
        clock: Clock | None = None,
        *,
        token: str = "STUB-ACCESS-TOKEN-2692",
        ttl_seconds: int = 7200,
        fail_times: int = 0,
    ) -> None:
        self._clock = clock or SystemClock()
        self._token = token
        self._ttl = ttl_seconds
        self._expires_at: float | None = None
        self._fail_times = fail_times
        self.refresh_count = 0
        self.fetch_failures = 0

    def get_token(self) -> str:
        if self._fail_times > 0:
            self._fail_times -= 1
            self.fetch_failures += 1
            raise WeChatRetryableError("access_token 获取失败（基础服务 503）", http_status=503)
        now = self._clock.monotonic()
        if self._expires_at is None or now >= self._expires_at:
            self.refresh_count += 1
            self._expires_at = now + self._ttl
        return self._token

    def invalidate(self) -> None:
        """被微信判定 token 失效（40001/42001）时清缓存，下次重新获取。"""
        self._expires_at = None


class StubSubscribeMessageClient:
    """可脚本化的发送桩。

    ``script`` 以 openid 为键，值是"结果序列"：按调用顺序消费，用完后回落到 ``default``。
    结果可以是 ``"ok"``、异常实例，或 ``(kind, code)`` 元组。

    ``on_send`` 回调在每次调用末尾触发（参数为调用快照与累计次数），测试用它模拟
    "推送进行中节目被下架"这类跨连接副作用。
    """

    def __init__(
        self,
        clock: Clock | None = None,
        *,
        script: dict[str, list[Any]] | None = None,
        default: Any = "ok",
        on_send: Any = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._script = {k: list(v) for k, v in (script or {}).items()}
        self._default = default
        self.calls: list[SendCall] = []
        self.attempts_by_openid: dict[str, int] = {}
        self.on_send = on_send
        self._msgid_seq = itertools.count(1)

    # -- 供测试使用的便捷设置 ------------------------------------------------
    def fail_next(self, openid: str, kind: str, code: int | None = None, times: int = 1) -> None:
        self._script.setdefault(openid, []).extend([(kind, code)] * times)

    def succeed_next(self, openid: str, times: int = 1) -> None:
        self._script.setdefault(openid, []).extend(["ok"] * times)

    def calls_for(self, openid: str) -> list[SendCall]:
        return [c for c in self.calls if c.openid == openid]

    # -- 协议实现 ------------------------------------------------------------
    def send(
        self,
        *,
        openid: str,
        template_id: str,
        page_path: str,
        data: dict[str, dict[str, str]],
        token: str,
        mini_program_state: str = "formal",
    ) -> SendResult:
        at = self._clock.monotonic()
        self.calls.append(
            SendCall(
                openid=openid,
                template_id=template_id,
                page_path=page_path,
                data=data,
                token=token,
                mini_program_state=mini_program_state,
                at=at,
            )
        )
        self.attempts_by_openid[openid] = self.attempts_by_openid.get(openid, 0) + 1
        outcome = self._next_outcome(openid)
        if self.on_send is not None:
            self.on_send(self.calls[-1], self.attempts_by_openid[openid])
        _raise_for(outcome)
        return SendResult(msgid=f"stub-msgid-{next(self._msgid_seq):06d}")

    def _next_outcome(self, openid: str) -> Any:
        queue = self._script.get(openid)
        if queue:
            return queue.pop(0)
        return self._default


def _raise_for(outcome: Any) -> None:
    if outcome is None or outcome == "ok":
        return
    if isinstance(outcome, Exception):
        raise outcome
    if isinstance(outcome, tuple):
        kind, code = outcome
        if kind == "retryable":
            raise WeChatRetryableError(
                f"微信接口 5xx/网络错误（{code if code is not None else 500}）",
                http_status=int(code) if code is not None else 500,
            )
        if kind == "rejected":
            raise WeChatRejectedError(
                f"用户拒收订阅消息（errcode={code}）", errcode=int(code) if code else None
            )
        if kind == "permanent":
            raise WeChatPermanentError(
                f"微信接口 4xx（errcode={code}）",
                errcode=int(code) if code else None,
                http_status=400,
            )
        if kind == "timeout":
            raise WeChatRetryableError("微信接口请求超时")
    raise TypeError(f"无法识别的桩结果：{outcome!r}")  # pragma: no cover
