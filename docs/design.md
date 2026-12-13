# 设计说明（S6-POD-028）

## 1. 为什么用事务性事件，而不是在发布接口里直接推

节目发布是一个高频改动状态的动作（返工、重新上线、批量排期），推送是慢且可能失败的外呼。
把两者放在一个 HTTP 事务里，会让"发布成功但推送超时"变成一次失败的发布。

所以：状态机 `publish()` 在**同一事务**里把节目置为 `published` 并写一条 `domain_event`
（`dedupe_key = podcast.episode.published:<episode_id>:<publish_seq>`），
推送由监听器异步消费。发布一定成功；推送失败只影响批次，不影响节目本身。

事件去重键带 `publish_seq`：第一次上线是 `...:1`，下架后再次上线是 `...:2`——
两条事件都要消费（第二条要记"不重复推送"），但同一 seq 的事件不会被消费两次。

## 2. 去重的三层

| 层 | 机制 | 挡的是什么 |
| --- | --- | --- |
| 事件层 | `domain_event.dedupe_key` 唯一 | 事件被重复写入 |
| 应用层 | 触发前 `SELECT push_log WHERE (episode_id, user_id)` | 正常路径的重复触发 |
| 数据库层 | `uq_push_log_episode_user` 唯一约束 | 并发 worker、事件重复投递、代码回归 |

第三层是硬保证：`push_log` 的行一旦存在，本节目对该用户的推送就永久结束——
**即使节目下架后重新上线、即使行被软删除**（唯一约束不含 `deleted_at`，这是刻意为之：
推送是"外呼"，不能因为后台清理明细就再发一次）。

## 3. 额度的归属与扣减

额度挂在订阅关系（`podcast_subscription`）上，不是挂用户。原因：同一位会员可以既订阅
某个栏目、又订阅"全部栏目"，两条订阅的额度来源不同（例如栏目订阅是运营赠送、全部订阅
是会员权益）。推送时按 `user_id` 去重，优先选更具体的 `scope='show'` 那条扣减。

扣减只在成功时发生，且是条件更新：

```sql
UPDATE podcast_subscription SET remaining_quota = remaining_quota - 1
WHERE id = :id AND remaining_quota > 0
```

`remaining_quota > 0` 防止并发下扣成负数（数据库另有 `ck_podcast_subscription_quota_non_negative`）。
用户拒收类错误码（默认 43101「用户拒绝接受消息」、43104「用户未订阅该消息」）说明这位用户
不想再收到，额度直接置 0，后续节目不再打扰——这也是"不调用发送接口"的另一种来源。

## 4. 失败分类与重试

| 分类 | 判定 | 动作 |
| --- | --- | --- |
| 可重试 | 连接错误、超时、HTTP 5xx、access_token 获取失败 | 指数退避，最多 `max_retries`(=3) 次重试 |
| 用户拒收 | `errcode ∈ rejection_errcodes` | 额度置 0，`skipped`，不重试 |
| 其他 4xx | 模板非法、参数超限、内容违规 | `failed`，不重试（重试只会再错一次） |
| 成功 | `errcode == 0` | `sent`，额度 -1 |

退避曲线：`min(base × multiplier^(n-1), retry_max_seconds)`，默认 0.2s / 0.4s / 0.8s。
每次**尝试**（含重试）都先取限速令牌，所以重试不会突破全局速率。

`attempts` 记录实际调用次数：失败重试用尽时是 `1 + max_retries`，4xx/拒收是 1，
取消/跳过是 0。口径在 README 里写死，避免"重试 3 次"被理解成"总共 3 次"。

## 5. 全局限速

令牌桶（`app/services/rate_limit.py`），容量默认 1 = 严格匀速 50ms 一条。
选令牌桶而不是"每 20 条 sleep 1 秒"：后者在批次末尾会积压突发，且无法约束重试流量。

实现上有一处必须小心：**不能用"令牌不足就 sleep 一点点再试"的循环**。时钟走到 1e6 秒量级后，
极小的 sleep 增量会被浮点精度吞掉，循环原地打转（本仓库的 `test_acquire_terminates_under_float_error`
就是这条回归用例）。现在等待一次就按缺口把令牌补到 1。

多实例部署：进程内桶只能保证单实例 20/s。多实例需要换 Redis 令牌桶或网关配额，
`PushService(limiter=...)` 已把限速器抽成可注入对象，替换不需要改业务代码。

## 6. 推送中途下架

每条消息发送前重新读一次节目状态（`SELECT status FROM podcast_episode WHERE id = ...`），
重试的退避前也读一次。一旦不是 `published`：

1. 当前这条记 `cancelled / episode_unpublished`；
2. 本批剩余目标逐个记 `cancelled`（不再调用接口）；
3. 批次收口时断言 `sent + failed + skipped + cancelled == total`。

为什么每条都查一次状态：一条状态查询是主键点查，成本远低于一条误发的小程序订阅消息
（订阅消息是一次性的，消耗用户的订阅额度，发出去收不回）。批次量大时可以改成
"每 K 条或每 N 毫秒查一次"，代价是下架后最多多发 K 条。

## 7. 并发与锁

| 场景 | 机制 |
| --- | --- |
| 两个 worker 消费同一事件 | `SELECT ... FOR UPDATE SKIP LOCKED`，后到者直接跳过 |
| 两个请求同时触发同一节目 | `uq_push_batch_running_episode` 部分唯一索引，第二个 409 |
| 两条消息抢同一用户 | 先插 `pending` 明细抢占，唯一索引冲突的一方退化为 skipped |
| 状态机并发发布 | `SELECT ... FOR UPDATE` 锁节目行，串行化状态迁移 |
| 额度并发扣减 | 条件 `UPDATE ... WHERE remaining_quota > 0` |

锁顺序固定为：节目行（状态机）→ 明细行（唯一索引抢占）→ 额度行（条件更新）→ 批次行（计数自增）。
批次计数用 `UPDATE ... SET sent = sent + 1` 的自增，不做"读-改-写"，避免丢更新。

## 8. 崩溃恢复

`pending` 明细代表"已抢占、未落结果"。worker 崩溃会留下这种行，而唯一索引又会阻止重发，
所以必须有收口动作：`PushService.recover_stale_pending(older_than_minutes=15)` 把超时的
`pending` 改为 `failed / stale_pending`，同时把对应批次的 `failed` 计数补上并在计数闭合时
闭合批次。它可重复执行（幂等：已不是 pending 的行不会被再改一次）。

## 9. 时区与字段截断

"上线时间"取 `first_published_at`（首次上线时间，重复上线不改写），按
`PODCAST_BUSINESS_TIMEZONE`（默认 `Asia/Shanghai`）格式化为 `YYYY-MM-DD HH:MM`。
微信 time 类型字段不接受 ISO 的 `T` 与时区后缀，直接透传会被判 47003。

标题与嘉宾名按 Unicode code point 截断到 20 字（微信 thing/name 类字段硬限 20），
并在配置层禁止把上限调到 20 以上——宁可启动失败，也不要线上批量 47003。
