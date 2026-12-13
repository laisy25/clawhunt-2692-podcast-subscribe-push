"""微信桩自身的行为：模板字段截断、上线时间格式、access_token 缓存、错误分类。

这些是"发出去的那条消息长什么样"的直接证据，所以单独覆盖，不藏在集成测试里。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.clock import FakeClock, format_publish_time
from app.errors import WeChatPermanentError, WeChatRejectedError, WeChatRetryableError
from app.services.wechat import (
    GUEST_FIELD,
    TIME_FIELD,
    TITLE_FIELD,
    StubAccessTokenProvider,
    StubSubscribeMessageClient,
    build_subscribe_payload,
    truncate_field,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_truncate_field_exactly_20_chars() -> None:
    long_title = "第一期：会员空间的产业连接与资源对接方法"  # 20 字
    assert len(truncate_field(long_title, 20)) == 20


def test_truncate_field_cuts_overlong_title_to_20() -> None:
    overlong = "第一期：会员空间的产业连接与资源对接方法论及其实践复盘"
    assert len(overlong) > 20
    assert truncate_field(overlong, 20) == overlong[:20]
    assert len(truncate_field(overlong, 20)) == 20


def test_truncate_field_collapses_whitespace() -> None:
    assert truncate_field("  张三   李四  ", 20) == "张三 李四"


def test_truncate_field_keeps_short_value() -> None:
    assert truncate_field("张三", 20) == "张三"


def test_build_payload_has_three_template_fields() -> None:
    payload = build_subscribe_payload(
        title="第一期：会员空间的产业连接",
        guest_display_name="张三",
        published_at=datetime(2026, 12, 6, 0, 0, tzinfo=UTC),
        business_tz=SHANGHAI,
        title_max_chars=20,
        guest_max_chars=20,
    )
    assert set(payload) == {TITLE_FIELD, GUEST_FIELD, TIME_FIELD}
    assert payload[TITLE_FIELD]["value"] == "第一期：会员空间的产业连接"
    assert payload[GUEST_FIELD]["value"] == "张三"
    assert payload[TIME_FIELD]["value"] == "2026-12-06 08:00"


def test_title_and_guest_fields_are_truncated_in_payload() -> None:
    payload = build_subscribe_payload(
        title="这是一个非常非常长的节目标题标题标题标题标题标题标题标题",
        guest_display_name="某位名字特别长的嘉宾嘉宾嘉宾嘉宾嘉宾嘉宾嘉宾",
        published_at=datetime(2026, 12, 6, 0, 0, tzinfo=UTC),
        business_tz=SHANGHAI,
    )
    assert len(payload[TITLE_FIELD]["value"]) == 20
    assert len(payload[GUEST_FIELD]["value"]) == 20


def test_publish_time_uses_business_timezone() -> None:
    moment = datetime(2026, 12, 6, 15, 30, tzinfo=UTC)
    assert format_publish_time(moment, SHANGHAI) == "2026-12-06 23:30"
    assert format_publish_time(moment, ZoneInfo("UTC")) == "2026-12-06 15:30"


def test_token_cached_between_calls() -> None:
    clock = FakeClock()
    provider = StubAccessTokenProvider(clock=clock, ttl_seconds=7200)
    first = provider.get_token()
    second = provider.get_token()
    assert first == second
    assert provider.refresh_count == 1


def test_token_refreshed_after_ttl() -> None:
    clock = FakeClock()
    provider = StubAccessTokenProvider(clock=clock, ttl_seconds=60)
    provider.get_token()
    clock.advance(61)
    provider.get_token()
    assert provider.refresh_count == 2


def test_token_fetch_failure_is_retryable() -> None:
    clock = FakeClock()
    provider = StubAccessTokenProvider(clock=clock, fail_times=1)
    with pytest.raises(WeChatRetryableError):
        provider.get_token()
    assert provider.fetch_failures == 1
    # 失败一次后恢复正常
    assert provider.get_token() == "STUB-ACCESS-TOKEN-2692"


def test_stub_records_call_payload() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock)
    result = client.send(
        openid="openid-a",
        template_id="tmpl-1",
        page_path="pages/podcast/episode?slug=ep-1&from=subscribe",
        data={TITLE_FIELD: {"value": "标题"}},
        token="token-1",
    )
    assert result.msgid.startswith("stub-msgid-")
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call.openid == "openid-a"
    assert call.template_id == "tmpl-1"
    assert call.page_path == "pages/podcast/episode?slug=ep-1&from=subscribe"
    assert call.token == "token-1"
    assert call.data[TITLE_FIELD]["value"] == "标题"


def test_stub_msgid_increments() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock)
    first = client.send(
        openid="a", template_id="t", page_path="p", data={}, token="k"
    ).msgid
    second = client.send(
        openid="b", template_id="t", page_path="p", data={}, token="k"
    ).msgid
    assert first != second


def test_scripted_5xx_raises_retryable() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock, script={"openid-a": [("retryable", 500)]})
    with pytest.raises(WeChatRetryableError) as excinfo:
        client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    assert excinfo.value.http_status == 500
    assert excinfo.value.kind == "retryable"


def test_scripted_timeout_raises_retryable() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock, script={"openid-a": [("timeout", None)]})
    with pytest.raises(WeChatRetryableError):
        client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")


def test_scripted_43101_raises_rejected() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock, script={"openid-a": [("rejected", 43101)]})
    with pytest.raises(WeChatRejectedError) as excinfo:
        client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    assert excinfo.value.errcode == 43101
    assert excinfo.value.kind == "rejected"


def test_scripted_40037_raises_permanent() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(clock=clock, script={"openid-a": [("permanent", 40037)]})
    with pytest.raises(WeChatPermanentError) as excinfo:
        client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    assert excinfo.value.errcode == 40037
    assert excinfo.value.kind == "permanent"


def test_script_is_consumed_in_order_then_falls_back() -> None:
    clock = FakeClock()
    client = StubSubscribeMessageClient(
        clock=clock, script={"openid-a": [("retryable", 500), "ok"]}
    )
    with pytest.raises(WeChatRetryableError):
        client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    client.send(openid="openid-a", template_id="t", page_path="p", data={}, token="k")
    assert client.attempts_by_openid["openid-a"] == 3


def test_on_send_hook_receives_attempt_number() -> None:
    clock = FakeClock()
    seen: list[int] = []
    client = StubSubscribeMessageClient(clock=clock, on_send=lambda call, n: seen.append(n))
    client.send(openid="a", template_id="t", page_path="p", data={}, token="k")
    client.send(openid="a", template_id="t", page_path="p", data={}, token="k")
    assert seen == [1, 2]


def test_fake_clock_advances_on_sleep() -> None:
    clock = FakeClock()
    start = clock.now()
    clock.sleep(30)
    assert clock.now() - start == timedelta(seconds=30)
