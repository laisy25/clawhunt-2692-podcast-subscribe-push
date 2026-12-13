"""全局限速：令牌桶。

工单要求"全局限速每秒 20 条"。选择令牌桶而不是"每 N 条 sleep(1)"，原因：

* 桶是**跨批次共享**的，同一进程里两个批次同时发也不会突破总速率；
* 容量为 1 时退化为严格匀速（每 1/rate 秒放行一条），便于用时间戳断言；
* 时钟与休眠器可注入，测试里用假时钟验证放行间隔，不必真的等。

分布式部署（多实例）时的说明见 README：单实例限 20/s；多实例需要把桶换成
Redis 令牌桶或网关侧配额（本单不引入 Redis 依赖，代码里已把 limiter 抽象成可替换对象）。
"""

from __future__ import annotations

from ..clock import Clock, Sleeper, SystemClock, SystemSleeper


class TokenBucket:
    def __init__(
        self,
        rate_per_second: float,
        *,
        capacity: float = 1.0,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second 必须为正")
        if capacity < 1:
            raise ValueError("capacity 必须 ≥ 1")
        self.rate = float(rate_per_second)
        self.capacity = float(capacity)
        self._clock = clock or SystemClock()
        self._sleeper = sleeper or SystemSleeper()
        self._tokens = float(capacity)
        self._last = self._clock.monotonic()
        self.waited_total = 0.0
        self.acquired = 0

    def _refill(self, now: float) -> None:
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._last = now

    def acquire(self) -> float:
        """取一个令牌；必要时休眠。返回本次等待秒数。

        注意：不能用"while 令牌不足就 sleep 一点点"的写法。浮点累加在等待值极小时
        会原地打转（时钟加到 1e6 秒量级后，1e-16 的增量被直接吞掉），
        真机上表现为死循环。这里等待一次就把令牌补到 1（等待时长已按缺口算过）。
        """
        now = self._clock.monotonic()
        self._refill(now)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            self.acquired += 1
            return 0.0

        deficit = (1.0 - self._tokens) / self.rate
        self._sleeper.sleep(deficit)
        waited = deficit

        now = self._clock.monotonic()
        self._refill(now)
        if self._tokens < 1.0:
            # 浮点兜底：已经按缺口等过了，直接补齐一个令牌（不会超过容量）
            self._tokens = 1.0
            self._last = now
        self._tokens -= 1.0
        self.acquired += 1
        self.waited_total += waited
        return waited

    def try_acquire(self) -> bool:
        """非阻塞取令牌（无需排队时返回 True）。"""
        self._refill(self._clock.monotonic())
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            self.acquired += 1
            return True
        return False
