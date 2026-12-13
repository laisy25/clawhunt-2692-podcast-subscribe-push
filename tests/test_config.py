"""配置解析：缺失必填项、数值越界、时区非法都要在启动期失败。"""

from __future__ import annotations

import pytest

from app.config import ConfigurationError, Settings

ENV_KEYS = (
    "PODCAST_DATABASE_URL",
    "PODCAST_PUSH_TEMPLATE_ID",
    "PODCAST_PUSH_RATE_LIMIT_PER_SECOND",
    "PODCAST_PUSH_RATE_BURST",
    "PODCAST_PUSH_MAX_RETRIES",
    "PODCAST_PUSH_RETRY_BASE_SECONDS",
    "PODCAST_PUSH_RETRY_MULTIPLIER",
    "PODCAST_PUSH_RETRY_MAX_SECONDS",
    "PODCAST_PUSH_REQUEST_TIMEOUT_SECONDS",
    "PODCAST_PUSH_TITLE_MAX_CHARS",
    "PODCAST_PUSH_GUEST_MAX_CHARS",
    "PODCAST_PUSH_REJECTION_ERRCODES",
    "PODCAST_BUSINESS_TIMEZONE",
    "PODCAST_PUSH_TOKEN_TTL_SECONDS",
    "PODCAST_STATEMENT_TIMEOUT_MS",
    "PODCAST_PUSH_PAGE_PATH_TEMPLATE",
    "PODCAST_DEFAULT_ORG_ID",
    "PODCAST_DEFAULT_SITE_ID",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def set_minimal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_DATABASE_URL", "postgresql+psycopg://app@127.0.0.1:5432/db")
    monkeypatch.setenv("PODCAST_PUSH_TEMPLATE_ID", "tmpl-abc")


def test_missing_database_url_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_PUSH_TEMPLATE_ID", "tmpl-abc")
    with pytest.raises(ConfigurationError, match="PODCAST_DATABASE_URL"):
        Settings.from_env()


def test_missing_template_id_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_DATABASE_URL", "postgresql+psycopg://app@127.0.0.1:5432/db")
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_TEMPLATE_ID"):
        Settings.from_env()


def test_defaults_match_work_order(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    settings = Settings.from_env()
    assert settings.rate_limit_per_second == 20.0
    assert settings.max_retries == 3
    assert settings.title_max_chars == 20
    assert settings.guest_max_chars == 20
    assert settings.rejection_errcodes == frozenset({43101, 43104})
    assert settings.page_path_template == "pages/podcast/episode?slug={slug}&from=subscribe"
    assert settings.business_timezone == "Asia/Shanghai"


def test_env_overrides_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_RATE_LIMIT_PER_SECOND", "30")
    monkeypatch.setenv("PODCAST_PUSH_MAX_RETRIES", "5")
    monkeypatch.setenv("PODCAST_PUSH_REJECTION_ERRCODES", "43101")
    monkeypatch.setenv("PODCAST_BUSINESS_TIMEZONE", "UTC")
    settings = Settings.from_env()
    assert settings.rate_limit_per_second == 30.0
    assert settings.max_retries == 5
    assert settings.rejection_errcodes == frozenset({43101})
    assert settings.business_timezone == "UTC"


@pytest.mark.parametrize("value", ["0", "-3", "abc", "1001"])
def test_invalid_rate_limit_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_RATE_LIMIT_PER_SECOND", value)
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_RATE_LIMIT_PER_SECOND"):
        Settings.from_env()


def test_title_limit_cannot_exceed_wechat_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_TITLE_MAX_CHARS", "21")
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_TITLE_MAX_CHARS"):
        Settings.from_env()


def test_invalid_timezone_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_BUSINESS_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ConfigurationError, match="时区"):
        Settings.from_env()


def test_page_template_must_have_slug(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_PAGE_PATH_TEMPLATE", "pages/podcast/episode")
    with pytest.raises(ConfigurationError, match="slug"):
        Settings.from_env()


def test_bad_rejection_errcodes_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_REJECTION_ERRCODES", "43101,oops")
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_REJECTION_ERRCODES"):
        Settings.from_env()


def test_max_retries_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_MAX_RETRIES", "9")
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_MAX_RETRIES"):
        Settings.from_env()


def test_negative_retry_base_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    set_minimal(monkeypatch)
    monkeypatch.setenv("PODCAST_PUSH_RETRY_BASE_SECONDS", "0")
    with pytest.raises(ConfigurationError, match="PODCAST_PUSH_RETRY_BASE_SECONDS"):
        Settings.from_env()
