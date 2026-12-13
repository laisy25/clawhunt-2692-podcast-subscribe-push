"""统一错误类型：调用方按 `code` 分支，不解析中文文案。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class AppError(Exception):
    code: str
    message: str
    status_code: int = 400
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - 便于日志
        return f"{self.code}: {self.message}"

    def to_envelope(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        return {"error": body}


class NotFoundError(AppError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(code=code, message=message, status_code=404, details=details)


class ConflictError(AppError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(code=code, message=message, status_code=409, details=details)


class ValidationError(AppError):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(code=code, message=message, status_code=422, details=details)


class PushInvariantError(RuntimeError):
    """批次计数与明细不一致——属于程序错误，必须让批次失败而不是继续发。"""


# --- 微信侧错误 ---------------------------------------------------------------


class WeChatError(Exception):
    """微信订阅消息接口错误基类。

    :param kind: ``retryable``（网络/超时/5xx）、``rejected``（用户拒收）、``permanent``（其他 4xx）
    """

    kind = "permanent"

    def __init__(
        self,
        message: str,
        *,
        errcode: int | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.errcode = errcode
        self.http_status = http_status


class WeChatRetryableError(WeChatError):
    """网络错误、超时、5xx：指数退避重试。"""

    kind = "retryable"


class WeChatRejectedError(WeChatError):
    """用户拒收类错误码（默认 43101/43104）：额度置 0，记 skipped，不重试。"""

    kind = "rejected"


class WeChatPermanentError(WeChatError):
    """其他 4xx（模板/参数/内容非法）：记 failed，不重试。"""

    kind = "permanent"
