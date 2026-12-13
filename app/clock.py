"""时间源与休眠器。

推送任务的限速与指数退避都依赖"现在几点"和"睡一会儿"，把这两个能力抽成对象，
测试里就能用假时钟验证节流曲线与退避序列，而不必真的等上几秒。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Protocol


class Clock(Protocol):
    """单调时钟：只用于测量间隔与限速。"""

    def monotonic(self) -> float: ...

    def now(self) -> datetime: ...


class Sleeper(Protocol):
    def sleep(self, seconds: float) -> None: ...


@dataclass(slots=True)
class SystemClock:
    """生产时钟：单调钟算间隔，带时区的 UTC 时间记录审计字段。"""

    monotonic_ns: object = field(default=time.monotonic_ns)
    wall: object = field(default=lambda: datetime.now(UTC))

    def monotonic(self) -> float:
        return float(self.monotonic_ns()) / 1e9

    def now(self) -> datetime:
        return self.wall()


class SystemSleeper:
    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


@dataclass(slots=True)
class FakeClock:
    """测试用时钟：sleep 由假休眠器推进，时间完全可控。"""

    current: float = 1_000_000.0
    wall: datetime = field(default_factory=lambda: datetime(2026, 12, 6, 0, 0, 0, tzinfo=UTC))
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.current

    def now(self) -> datetime:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.current += seconds
        self.wall = self.wall + timedelta(seconds=seconds)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)


def format_publish_time(value: datetime, tz: tzinfo) -> str:
    """订阅消息里的「上线时间」字段：业务时区 `YYYY-MM-DD HH:MM`。

    微信订阅消息的 time 类型字段只接受这种秒级精度的文本，不接受 ISO 的 `T`/时区后缀。
    """
    local = value.astimezone(tz)
    return local.strftime("%Y-%m-%d %H:%M")
