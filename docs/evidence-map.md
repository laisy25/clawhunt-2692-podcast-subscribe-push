# 验收 → 用例 → 证据对照

测试跑在真实 PostgreSQL 16.9（`alembic upgrade head` 建表，每例 TRUNCATE），
全量输出见 `evidence/tests.txt`（129 passed）。下表列每条验收的主用例与补充用例。

## 验收 1：同一节目触发两次发布，每位订阅者只收到 1 条

| 用例 | 断言 |
| --- | --- |
| `tests/test_publish_dedupe.py::test_second_publish_does_not_resend` | 发布 → 下架 → 再发布：第一批 `sent=3`，第二批 `sent=0/skipped=3`；每个 openid 只被调用 1 次；额度只扣 1 |
| `tests/test_publish_dedupe.py::test_duplicate_trigger_does_not_resend` | 同一节目连续触发两次：第二次 `total=2/sent=0/skipped=2`，调用总数仍是 2 |
| `tests/test_publish_dedupe.py::test_republish_after_unpublish_does_not_resend` | 2 位订阅者：下架后重发，调用数不增加 |
| `tests/test_publish_dedupe.py::test_second_batch_marks_existing_pushes_as_skipped` | 第二批的 `skipped` 等于订阅数，且 `sent+failed+skipped+cancelled == total` |
| `tests/test_constraints.py::test_push_log_unique_per_episode_and_user` | 直接插两条 `(episode_id, user_id)` → `IntegrityError`，库里只剩 1 行 |

HTTP 证据：`evidence/http-transcript.txt` 里首次发布 `total=5 sent=4 skipped=1`，
下架后重新上线 `total=5 sent=0 skipped=5`。

## 验收 2：额度为 0 的用户计入 skipped，且不调用发送接口

| 用例 | 断言 |
| --- | --- |
| `tests/test_quota_skip.py::test_zero_quota_user_is_skipped_without_api_call` | 额度 0 → `skipped/quota_exhausted`、`attempts=0`、桩的 `calls == []` |
| `tests/test_quota_skip.py::test_zero_quota_user_still_counted_in_total` | 2 位订阅者（1 位额度 0）：`total=2 sent=1 skipped=1`，额度 0 者无调用 |
| `tests/test_quota_skip.py::test_quota_exhausted_on_second_episode_is_skipped` | 额度 1 用完后，第二期上线记 skipped 且不调用接口 |
| `tests/test_quota_skip.py::test_skipped_and_sent_rows_coexist` | 同一批里 sent 与 skipped 明细并存，状态与原因正确 |

## 验收 3：模拟 5xx 时同一用户最多重试 3 次

| 用例 | 断言 |
| --- | --- |
| `tests/test_retry.py::test_5xx_retries_three_times_then_fails` | 持续 500 → 该 openid 恰好 4 次调用（首发 + 3 次重试），`attempts=4`、`failed/retry_exhausted` |
| `tests/test_retry.py::test_backoff_delays_double` | 退避序列 `0.01 → 0.02 → 0.04` |
| `tests/test_retry.py::test_backoff_is_capped_by_max_seconds` | 上限生效：`0.01 → 0.015 → 0.015` |
| `tests/test_retry.py::test_5xx_then_success_marks_sent` | 2 次 502 后成功：1 条消息、`attempts=3`、额度 -1 |
| `tests/test_retry.py::test_retry_limit_applies_per_user` | 2 位用户各 4 次，互不占用对方预算 |
| `tests/test_retry.py::test_max_retries_zero_means_single_attempt` | 把 `max_retries` 配成 0 时只调用 1 次 |
| `tests/test_retry.py::test_unpublish_during_retry_cancels` | 重试等待期间下架 → 不再重试，记 `cancelled` |

## 验收 4：推送中途下架后 sent + failed + skipped + cancelled 等于 total

| 用例 | 断言 |
| --- | --- |
| `tests/test_publish_dedupe.py::test_unpublish_mid_push_cancels_remaining` | 6 位订阅者、第 3 条发送时下架：`sent=3 cancelled=3`，四类之和 6 == total，批次 `status=cancelled` |
| `tests/test_publish_dedupe.py::test_mixed_outcomes_close_the_batch` | 成功/额度 0/5xx 用尽/拒收 混合：`2+1+2+0 == 5`，批次 `status=partial` |
| `tests/test_constraints.py::test_batch_counters_cannot_exceed_total` | 数据库层：计数之和超过 `total` 直接 `IntegrityError` |
| `tests/test_constraints.py::test_batch_counter_check_allows_exact_close` | 恰好等于 `total` 允许 |

## 其它关键保证

| 主题 | 用例 |
| --- | --- |
| 跳转路径与模板字段 | `tests/test_publish_dedupe.py::test_log_records_page_path_and_msgid`、`tests/test_api.py::test_page_path_uses_slug_and_subscribe_source` |
| 字段截断到 20 字 / 时间格式 | `tests/test_wechat_stub.py`（`test_truncate_field_*`、`test_build_payload_has_three_template_fields`） |
| access_token 缓存 | `tests/test_wechat_stub.py::test_token_cached_between_calls`、`test_token_refreshed_after_ttl` |
| 全局限速 20/s | `tests/test_rate_limit_integration.py`（假时钟精确 0.05s + 真时钟墙钟） |
| 状态机拒绝重复发布 | `tests/test_state_machine.py::test_publish_twice_conflicts` |
| 崩溃残留收口 | `tests/test_recovery.py::test_stale_pending_is_closed_as_failed` |
| 迁移可回滚 | `tests/test_constraints.py::test_migration_downgrade_then_upgrade` |
| 公共列 / 索引真实存在 | `tests/test_constraints.py::test_standard_columns_on_business_tables`、`test_key_indexes_exist` |
