"""运行配置：全部来自环境变量。

约定（与工单统一技术要求一致）：

* 配置与密钥只从环境变量读取，代码里不出现任何默认密钥、模板 ID 或连接串；
* 缺失必需项、数值越界、时区非法一律在启动时抛 :class:`ConfigurationError`，
  不做静默降级——避免把配置错误变成线上"永远不推送"或"无限速"。
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_PAGE_PATH_TEMPLATE = "pages/podcast/episode?slug={slug}&from=subscribe"
DEFAULT_REJECTION_ERRCODES = "43101,43104"


class ConfigurationError(RuntimeError):
    """配置缺失或取值非法。"""


def _raw(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _required(name: str) -> str:
    value = _raw(name)
    if value is None:
        raise ConfigurationError(f"缺少必需的环境变量 {name}")
    return value


def _int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = _raw(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - 只由配置错误触发
        raise ConfigurationError(f"{name} 必须是整数，收到 {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} 必须在 [{minimum}, {maximum}] 内，收到 {value}")
    return value


def _float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = _raw(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:  # pragma: no cover
        raise ConfigurationError(f"{name} 必须是数字，收到 {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} 必须在 [{minimum}, {maximum}] 内，收到 {value}")
    return value


def _uuid(name: str, default: uuid.UUID) -> uuid.UUID:
    raw = _raw(name)
    if raw is None:
        return default
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} 必须是 UUID，收到 {raw!r}") from exc


def _errcodes(name: str) -> frozenset[int]:
    raw = _raw(name) or DEFAULT_REJECTION_ERRCODES
    codes: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            codes.add(int(part))
        except ValueError as exc:
            raise ConfigurationError(f"{name} 只能包含逗号分隔的整数，收到 {part!r}") from exc
    if not codes:
        raise ConfigurationError(f"{name} 不能为空")
    return frozenset(codes)


@dataclass(frozen=True, slots=True)
class Settings:
    """一次运行的全部配置（不可变，便于在测试里精确构造）。"""

    database_url: str
    template_id: str
    rate_limit_per_second: float = 20.0
    rate_burst: int = 1
    max_retries: int = 3
    retry_base_seconds: float = 0.2
    retry_multiplier: float = 2.0
    retry_max_seconds: float = 5.0
    request_timeout_seconds: float = 5.0
    title_max_chars: int = 20
    guest_max_chars: int = 20
    business_timezone: str = "Asia/Shanghai"
    rejection_errcodes: frozenset[int] = field(
        default_factory=lambda: _errcodes("PODCAST_PUSH_REJECTION_ERRCODES")
    )
    token_ttl_seconds: int = 7200
    statement_timeout_ms: int = 8000
    page_path_template: str = DEFAULT_PAGE_PATH_TEMPLATE
    default_org_id: uuid.UUID = uuid.UUID("11111111-1111-1111-1111-111111111111")
    default_site_id: uuid.UUID = uuid.UUID("22222222-2222-2222-2222-222222222222")

    def __post_init__(self) -> None:
        if not self.database_url:
            raise ConfigurationError("database_url 不能为空")
        if not self.template_id:
            raise ConfigurationError("template_id 不能为空")
        if not 0 < self.rate_limit_per_second <= 1000:
            raise ConfigurationError("rate_limit_per_second 必须在 (0, 1000] 内")
        if not 1 <= self.rate_burst <= 200:
            raise ConfigurationError("rate_burst 必须在 [1, 200] 内")
        if not 0 <= self.max_retries <= 5:
            raise ConfigurationError("max_retries 必须在 [0, 5] 内")
        if self.retry_base_seconds <= 0:
            raise ConfigurationError("retry_base_seconds 必须大于 0")
        if self.retry_multiplier < 1:
            raise ConfigurationError("retry_multiplier 必须 ≥ 1")
        if not 1 <= self.title_max_chars <= 20:
            raise ConfigurationError("title_max_chars 必须在 [1, 20] 内（订阅消息字段长度限制）")
        if not 1 <= self.guest_max_chars <= 20:
            raise ConfigurationError("guest_max_chars 必须在 [1, 20] 内")
        try:
            ZoneInfo(self.business_timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigurationError(f"业务时区非法：{self.business_timezone}") from exc
        if "{slug}" not in self.page_path_template:
            raise ConfigurationError("page_path_template 必须包含 {slug} 占位符")
        if not self.rejection_errcodes:
            raise ConfigurationError("rejection_errcodes 不能为空")

    @classmethod
    def from_env(cls) -> "Settings":
        """从环境变量构造；任何非法值都直接抛错（启动即失败）。"""
        return cls(
            database_url=_required("PODCAST_DATABASE_URL"),
            template_id=_required("PODCAST_PUSH_TEMPLATE_ID"),
            rate_limit_per_second=_float(
                "PODCAST_PUSH_RATE_LIMIT_PER_SECOND", 20.0, minimum=0.001, maximum=1000
            ),
            rate_burst=_int("PODCAST_PUSH_RATE_BURST", 1, minimum=1, maximum=200),
            max_retries=_int("PODCAST_PUSH_MAX_RETRIES", 3, minimum=0, maximum=5),
            retry_base_seconds=_float(
                "PODCAST_PUSH_RETRY_BASE_SECONDS", 0.2, minimum=0.001, maximum=60
            ),
            retry_multiplier=_float(
                "PODCAST_PUSH_RETRY_MULTIPLIER", 2.0, minimum=1.0, maximum=10.0
            ),
            retry_max_seconds=_float(
                "PODCAST_PUSH_RETRY_MAX_SECONDS", 5.0, minimum=0.001, maximum=120
            ),
            request_timeout_seconds=_float(
                "PODCAST_PUSH_REQUEST_TIMEOUT_SECONDS", 5.0, minimum=0.1, maximum=60
            ),
            title_max_chars=_int("PODCAST_PUSH_TITLE_MAX_CHARS", 20, minimum=1, maximum=20),
            guest_max_chars=_int("PODCAST_PUSH_GUEST_MAX_CHARS", 20, minimum=1, maximum=20),
            business_timezone=_raw("PODCAST_BUSINESS_TIMEZONE") or "Asia/Shanghai",
            rejection_errcodes=_errcodes("PODCAST_PUSH_REJECTION_ERRCODES"),
            token_ttl_seconds=_int(
                "PODCAST_PUSH_TOKEN_TTL_SECONDS", 7200, minimum=60, maximum=86400
            ),
            statement_timeout_ms=_int(
                "PODCAST_STATEMENT_TIMEOUT_MS", 8000, minimum=100, maximum=60000
            ),
            page_path_template=_raw("PODCAST_PUSH_PAGE_PATH_TEMPLATE")
            or DEFAULT_PAGE_PATH_TEMPLATE,
            default_org_id=_uuid(
                "PODCAST_DEFAULT_ORG_ID", uuid.UUID("11111111-1111-1111-1111-111111111111")
            ),
            default_site_id=_uuid(
                "PODCAST_DEFAULT_SITE_ID", uuid.UUID("22222222-2222-2222-2222-222222222222")
            ),
        )
